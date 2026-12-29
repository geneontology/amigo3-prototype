"""View profiles: named, composable presets of features that decide what pages show.

A profile only hides things. It never removes a route, changes a result or grants
access; login does that (docs/login.md). See docs/profiles.md.

A profile expression combines profiles and features with ``+`` and ``-``, e.g.
``go_central``, ``public+reviews`` or ``go_central-chat``. A viewer's expression
comes from, in order: ``?profile=`` on the request, the ``amigo3_profile`` cookie,
the signed-in account's assignment, then the deployment default.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path

import yaml

from amigo3.errors import RequestError

CONFIG = yaml.safe_load((Path(__file__).parent / "profiles.yaml").read_text())
COOKIE = "amigo3_profile"
COOKIE_TTL = 365 * 24 * 60 * 60
KINDS = ("collections", "fields", "tabs", "nav")
# What a profile may preset for a search collection; a URL that sets one wins.
DEFAULT_KEYS = {"sort": str, "display": str, "facet_groups": list, "filters": dict}
NAME = r"[a-z][a-z0-9_]*"
EXPRESSION = re.compile(rf"[+-]?{NAME}(?:[+-]{NAME})*")
TERM = re.compile(rf"([+-]?)({NAME})")
MAX_EXPRESSION = 200


@dataclass(frozen=True)
class View:
    """One viewer's resolved profile: the features that are on, and what they hide."""

    id: str
    label: str
    features: frozenset[str]
    hidden: dict[str, frozenset[str]]
    source: str  # url, cookie, account or default
    default: str  # what this viewer gets without an explicit choice
    default_source: str = "default"  # account or default
    defaults: dict = dataclass_field(default_factory=dict)  # collection -> starting sort, display, filters...

    def on(self, feature: str) -> bool:
        return feature in self.features

    def shows(self, kind: str, name: str) -> bool:
        return name not in self.hidden[kind]

    def blank(self, row: dict) -> dict:
        """Empty this view's hidden fields in a record, keeping its shape.

        >>> view = Profiles().view("public")
        >>> view.blank({"symbol": "A", "has_review": True, "review_actions": ["ACCEPT"]})
        {'symbol': 'A', 'has_review': False, 'review_actions': []}
        """
        for field in self.hidden["fields"].intersection(row):
            value = row[field]
            row[field] = (
                []
                if isinstance(value, list)
                else False
                if isinstance(value, bool)
                else 0
                if isinstance(value, int)
                else None
            )
        return row


def check_defaults(defaults: dict, owner: str):
    for collection, values in defaults.items():
        for key, value in values.items():
            if not isinstance(value, DEFAULT_KEYS.get(key, ())):
                raise ValueError(f"Invalid default {key} for {collection} in {owner}")
        for field_values in values.get("filters", {}).values():
            if not isinstance(field_values, list) or not field_values:
                raise ValueError(f"Default filters in {owner} need a list of values")


class Profiles:
    def __init__(
        self, config: dict | None = None, default: str | None = None, assignments: Path | None = None
    ):
        config = config or CONFIG
        self.features = config["features"]
        self.profiles = config["profiles"]
        for name in [*self.features, *self.profiles]:
            if not re.fullmatch(NAME, name):
                raise ValueError(f"Invalid profile or feature name: {name}")
        if set(self.features) & set(self.profiles):
            raise ValueError("Profile and feature names must differ")
        self.owners = {kind: {} for kind in KINDS}
        for feature, spec in self.features.items():
            unknown = set(spec) - {"label", "description", "defaults", *KINDS}
            if unknown:
                raise ValueError(f"Unknown keys in feature {feature}: {sorted(unknown)}")
            check_defaults(spec.get("defaults") or {}, f"feature {feature}")
            for kind in KINDS:
                for thing in spec.get(kind, []):
                    self.owners[kind].setdefault(thing, set()).add(feature)
        for name, spec in self.profiles.items():
            self.profile_features(name)  # Validate extends chains and feature names.
            if "defaults" in spec:
                # A view is just the features it turns on, so any combination gets the
                # same defaults as the preset with those features.
                raise ValueError(f"Profile {name}: search defaults belong to features, not profiles")
            unknown = set(spec) - {"label", "description", "extends", "features"}
            if unknown:
                raise ValueError(f"Unknown keys in profile {name}: {sorted(unknown)}")
        self.default = self.parse(default or config["default"])[0]
        self.assignments_file = Path(assignments) if assignments else None
        self._assignments = (None, {})
        if self.assignments_file:
            # Refuse an invalid initial configuration; later bad edits are ignored.
            self._assignments = (self._stamp(), self._read_assignments())

    @classmethod
    def from_env(cls, default: str | None = None):
        return cls(
            default=default or os.environ.get("AMIGO3_PROFILE") or None,
            assignments=os.environ.get("AMIGO3_PROFILE_ASSIGNMENTS_FILE") or None,
        )

    def profile_features(self, name: str, seen: tuple[str, ...] = ()) -> frozenset[str]:
        if name in seen:
            raise ValueError(f"Profile extends itself: {' -> '.join([*seen, name])}")
        profile = self.profiles[name]
        parent = profile.get("extends")
        if parent is not None and parent not in self.profiles:
            raise ValueError(f"Profile {name} extends unknown profile {parent}")
        features = set(self.profile_features(parent, (*seen, name)) if parent else ())
        for feature in profile.get("features", []):
            if feature not in self.features:
                raise ValueError(f"Profile {name} uses unknown feature {feature}")
            features.add(feature)
        return frozenset(features)

    def feature_defaults(self, features: frozenset[str]) -> dict:
        """The search defaults of the features that are on, merged in configuration order.

        Facet groups accumulate and filters merge by field; for sort and display the
        later feature wins.
        """
        merged = {}
        for feature, spec in self.features.items():
            if feature not in features:
                continue
            for collection, values in (spec.get("defaults") or {}).items():
                target = merged.setdefault(collection, {})
                for key, value in values.items():
                    if key == "facet_groups":
                        target[key] = [
                            *target.get(key, []),
                            *(g for g in value if g not in target.get(key, [])),
                        ]
                    elif key == "filters":
                        target[key] = {**target.get(key, {}), **value}
                    else:
                        target[key] = value
        return merged

    def parse(self, expression: str) -> tuple[str, str, frozenset[str]]:
        """Return the canonical id, a label and the features an expression turns on.

        >>> profiles = Profiles()
        >>> profiles.parse("public+reviews")[:2]
        ('public+reviews', 'Standard + AI reviews')
        >>> profiles.parse("public reviews curation predictions chat")[:2]  # '+' decoded from a URL
        ('go_central', 'GO Central')
        >>> profiles.parse("go_central-chat")[:2]
        ('go_central-chat', 'GO Central − Research chat')
        """
        text = expression.strip().lower().replace(" ", "+")
        if len(text) > MAX_EXPRESSION or not EXPRESSION.fullmatch(text):
            raise RequestError("A profile is names joined by + or -, e.g. public+reviews")
        features, base = set(), None
        for sign, name in TERM.findall(text):
            if name in self.profiles:
                values = self.profile_features(name)
                base = base or name
            elif name in self.features:
                values = {name}
            else:
                raise RequestError(f"Unknown profile or feature: {name}")
            features = features - values if sign == "-" else features | values
        features = frozenset(features)
        if not base and not features:
            # The view would have no name; with a profile to start from, it is e.g. public-chat.
            raise ValueError(f"{text} turns nothing on; name the profile it starts from, e.g. public-chat")
        # Name a combination after a profile with exactly its features, preferring the
        # one it starts from: profiles can share features and differ in defaults.
        candidates = [base, *self.profiles] if base else self.profiles
        exact = next((name for name in candidates if self.profile_features(name) == features), None)
        if exact:
            return exact, self.profiles[exact]["label"], features
        start = self.profile_features(base) if base else frozenset()
        # Feature order follows the configuration, so equal views share one id.
        added = [f for f in self.features if f in features - start]
        removed = [f for f in self.features if f in start - features]
        parts = ([base] if base else []) + ["+" + f for f in added] + ["-" + f for f in removed]
        labels = ([self.profiles[base]["label"]] if base else []) + [
            *("+ " + self.features[f]["label"] for f in added),
            *("− " + self.features[f]["label"] for f in removed),
        ]
        return "".join(parts).lstrip("+"), " ".join(labels).removeprefix("+ "), features

    def view(
        self, expression: str, source: str = "default", default: str | None = None, default_source="default"
    ) -> View:
        identifier, label, features = self.parse(expression)
        hidden = {
            kind: frozenset(thing for thing, owners in self.owners[kind].items() if not owners & features)
            for kind in KINDS
        }
        return View(
            identifier,
            label,
            features,
            hidden,
            source,
            default or self.default,
            default_source,
            self.feature_defaults(features),
        )

    def _stamp(self):
        try:
            stat = self.assignments_file.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def _read_assignments(self) -> dict[int, str]:
        """``{"github_ids": {"<numeric id>": "<profile expression>"}}``; no file means none."""
        if not self.assignments_file.exists():
            return {}
        value = json.loads(self.assignments_file.read_text())
        if (
            not isinstance(value, dict)
            or set(value) != {"github_ids"}
            or not isinstance(value["github_ids"], dict)
            or any(not key.isdigit() or int(key) <= 0 for key in value["github_ids"])
            or any(not isinstance(v, str) for v in value["github_ids"].values())
        ):
            raise ValueError(
                'Profile assignments must be {"github_ids": {"<numeric GitHub ID>": "<profile>"}}'
            )
        return {int(key): self.parse(expression)[0] for key, expression in value["github_ids"].items()}

    def assigned(self, github_id: int) -> str | None:
        if not self.assignments_file:
            return None
        stamp = self._stamp()
        if stamp != self._assignments[0]:
            try:
                self._assignments = (stamp, self._read_assignments())
            except (OSError, ValueError):
                # A malformed edit falls back to the deployment default for everyone.
                self._assignments = (stamp, {})
        return self._assignments[1].get(github_id)

    def resolve(self, request) -> View:
        """The view for an HTTP request: URL, then cookie, then account, then default."""
        default, source = self.default, "default"
        auth = getattr(request.app.state, "auth", None)
        session = auth.session(request) if auth else None
        if session and (assigned := self.assigned(session.user["id"])):
            default, source = assigned, "account"
        for origin, value in (
            ("url", request.query_params.get("profile")),
            ("cookie", request.cookies.get(COOKIE)),
        ):
            if value:
                try:
                    return self.view(value, origin, default, source)
                except ValueError:
                    continue  # An unknown name (e.g. a removed profile) is ignored.
        return self.view(default, source, default, source)

    def describe(self, view: View) -> dict:
        """The JSON the browser and API clients use to show and change the view."""
        return {
            "id": view.id,
            "label": view.label,
            "source": view.source,
            "default": view.default,
            "default_label": self.parse(view.default)[1],
            "default_source": view.default_source,
            "features": [f for f in self.features if view.on(f)],
            "hidden": {kind: sorted(view.hidden[kind]) for kind in KINDS},
            "defaults": view.defaults,
            "choices": {
                "profiles": [
                    {
                        "id": name,
                        "label": spec["label"],
                        "description": spec.get("description", ""),
                        "features": [f for f in self.features if f in self.profile_features(name)],
                    }
                    for name, spec in self.profiles.items()
                ],
                "features": [
                    {"id": name, "label": spec["label"], "description": spec.get("description", "")}
                    for name, spec in self.features.items()
                ],
            },
        }


def present_collection(name: str, config: dict, view: View) -> dict:
    """A collection's presentation for a view: hidden fields left out, defaults added.

    Fields stay declared (marked ``hidden``) so filters in shared URLs keep working;
    they just are not offered as facets, columns, sorts, display fields or charts.
    Only changed parts are copied: the input (e.g. the catalog) is never modified.
    """
    config = hide_fields(name, config, view)
    config["defaults"] = usable_defaults(config, view.defaults.get(name, {}))
    return config


def usable_defaults(config: dict, wanted: dict) -> dict:
    """The defaults a presented collection can honor; others (e.g. a hidden display) drop out.

    Older snapshots can lack a field or option, so this filters rather than fails.
    """
    usable = {}
    if wanted.get("sort") in config["sort_options"]:
        usable["sort"] = wanted["sort"]
    if wanted.get("display") in config.get("display_presets", {}):
        usable["display"] = wanted["display"]
    groups = {group["id"] for group in config.get("facet_groups", [])}
    if any(group in groups for group in wanted.get("facet_groups", [])):
        usable["facet_groups"] = [group for group in wanted["facet_groups"] if group in groups]
    fields = config["fields"]
    filters = {
        field: values
        for field, values in wanted.get("filters", {}).items()
        if field in fields and not fields[field].get("hidden")
    }
    if filters:
        usable["filters"] = filters
    return usable


def hide_fields(name: str, config: dict, view: View) -> dict:
    """A copy of a collection's presentation without the fields this view hides."""
    # Display-only fields (e.g. annotation assessments) are not projection fields.
    hidden = view.hidden["fields"].intersection([*config["fields"], *config.get("display_fields", {})])
    # `tab: false` in search.yaml: queryable and linkable, but never offered as a tab.
    config = {**config, "hidden": config.get("tab") is False or not view.shows("collections", name)}
    if not hidden:
        return config

    def keep(values):
        return [value for value in values if value not in hidden]

    config["fields"] = {
        field: {**spec, "hidden": True} if field in hidden else spec
        for field, spec in config["fields"].items()
    }
    config["facets"] = keep(config["facets"])
    config["columns"] = keep(config.get("columns", []))
    if "facet_groups" in config:
        groups = [
            {**group, "fields": keep(group["fields"])}
            | ({"more_fields": keep(group["more_fields"])} if "more_fields" in group else {})
            for group in config["facet_groups"]
        ]
        config["facet_groups"] = [group for group in groups if group["fields"]]
    config["sort_options"] = {
        # Recommended ranking is the same in every view; only explicit choices are hidden.
        key: option
        for key, option in config["sort_options"].items()
        if key == "recommended" or not any(clause["field"] in hidden for clause in option["sort"])
    }
    if "display_fields" in config:
        config["display_fields"] = {k: v for k, v in config["display_fields"].items() if k not in hidden}
    if "display_presets" in config:
        config["display_presets"] = {
            key: {**preset, "fields": keep(preset["fields"])}
            for key, preset in config["display_presets"].items()
            if keep(preset["fields"]) or not preset["fields"]
        }
    config["range_facets"] = {k: v for k, v in config.get("range_facets", {}).items() if k not in hidden}
    if config.get("dashboard"):
        dashboard = config["dashboard"] = {**config["dashboard"]}
        for key in ("fields", "cards", "distributions", "joint"):
            if key in dashboard:
                dashboard[key] = keep(dashboard[key])
        if len(dashboard.get("joint", [])) != 2:
            dashboard["joint"] = []
        if dashboard["group"] in hidden and dashboard["fields"]:
            dashboard["group"] = dashboard["fields"][0]
        if dashboard["split"] in hidden or dashboard["split"] == dashboard["group"]:
            dashboard["split"] = ""
    return config


def present_collections(collections: dict, view: View) -> dict:
    return {name: present_collection(name, config, view) for name, config in collections.items()}
