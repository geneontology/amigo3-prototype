# View profiles

AmiGO 3 has features that most visitors don't need, such as AI gene reviews,
curation checks and predictions, alongside ones everyone uses. **Each user chooses
what pages show, at run time,** from the View menu in the header. They can pick a
preset (a **profile**) and turn single **features** on or off on top of it. Every
profile and feature is available to everyone; there is no server allowlist. Server
settings are optional and only choose the view a new visitor starts with.

Each feature owns a set of search tabs, facet fields, detail-page tabs and nav
links, and can set search defaults. Features and presets are declared in
[`src/amigo3/profiles.yaml`](../src/amigo3/profiles.yaml).

| Profile | Features on |
|---|---|
| **Standard** (`public`, where new visitors start) | Research chat |
| **GO Central** (`go_central`) | Research chat, AI reviews, curation checks, predictions |

| Feature | What it owns | Standard | GO Central |
|---|---|---|---|
| `chat` (Research chat) | Chat nav link and "Chat about this" buttons. Using chat still requires sign-in | on | on |
| `reviews` (AI reviews) | Reports and Projects search tabs; review facets, columns, sorts, the annotation *Review* display and *Review details* on annotation cards; gene-page core functions, review summary, assessments, and the Questions, References and Reports tabs; GO-CAM and family review sections; reviewer flags on cited references. Its search default shows the review facet groups from the start | off | on |
| `curation` (Curation checks) | Rules & mappings and GO rules search tabs; rule-violation facets and badges | off | on |
| `predictions` | Predictions nav link and gene-page tab | off | on |

Anything no feature owns, such as genes, annotations, GO terms, GO-CAMs, modules,
families, megamodels and enrichment, is always shown.

The same gene in each view. Standard (first) shows upstream annotations, pathways
and evolution. GO Central (second) adds the review's core functions and summary,
References, Questions & experiments, Predictions and Reports:

![GENE1 in Standard: Annotations, Pathways and Evolution tabs](images/issue-91/gene-public.png)

![GENE1 in GO Central: Core Functions, Annotations, Predictions, Pathways, Evolution, References, Questions and Reports tabs](images/issue-91/gene-go-central.png)

## Choosing a view

The **View** chip in the header names the current view. Its menu switches between
presets and turns single features on or off on top of one (e.g. *GO Central − Research
chat*). The choice is kept in an `amigo3_profile` cookie for a year, so a user picks
it once per browser.

![The View menu: presets above, single features below, with Research chat turned off](images/issue-91/view-menu-custom.png)

A view is a profile expression: profiles and features joined with `+` or `-`, such as
`public+reviews` or `go_central-chat`. Profiles combine by their features, so a view
is fully described by the features it turns on. The server names a combination
after the preset with the same features, so `public+reviews+curation+predictions`
becomes `go_central`. An expression without a profile starts from nothing, so it must
turn at least one feature on: `reviews` is a view, `-chat` is invalid, and
`public-chat` is the view without any feature.

Each request resolves its view in this order:

1. `?profile=` on the URL. A link therefore opens the view its sender used. The page
   also stores it as the visitor's choice, so their next pages match. The chip makes
   the switch visible, and *Back to …* in its menu returns to where they started.
2. The `amigo3_profile` cookie (the visitor's own choice).
3. Optional: the signed-in account's starting view (below).
4. Optional: the site's starting view, `serve --profile`, else `AMIGO3_PROFILE`, else
   `public`.

Steps 3 and 4 only choose where someone starts. Nothing on the server restricts
which views a user can choose or combine.

An invalid expression or unknown name, for example a profile that has since been removed,
is ignored, and resolution moves on to the next source. The site's starting view is
checked at startup instead: an invalid one stops the server. `GET /api/profile` returns the resolved view,
what it hides, and the choices. API clients can pass `?profile=` to any endpoint.

## Optional: per-account starting views

Users don't need this; their own choice is remembered in their browser. It only
saves a signed-in user picking their view again on each new browser. With
[GitHub login](login.md) configured, set `AMIGO3_PROFILE_ASSIGNMENTS_FILE` to a JSON
file mapping numeric GitHub IDs to expressions:

```json
{"github_ids": {"50745": "go_central", "1234": "public+reviews"}}
```

Resolve an ID with `gh api users/HANDLE --jq .id`. Edits take effect on the next
request. An invalid file at startup stops the server. A malformed later edit is
ignored, and everyone falls back to the deployment default. A missing file assigns
nobody. The AWS deployment reads `/etc/amigo3/access/profiles.json`
([deployment](deployment.md)).

## Rules

- **Views hide; they never break routes.** A hidden collection's records, detail
  pages and API endpoints still work. A link to one still opens it, with its own
  search tab. A link to a hidden detail-page tab (e.g. `#reports`) still opens that
  tab. The gene page's Questions and References tabs are built only from review
  documents. A link into either (`#questions`, `#experiments`, `#references` or an
  item in them) fetches those documents with `/api/genes/{id}?include=review_documents`
  and opens both tabs. The rest of the page stays in the current view. Hidden fields
  stay declared in `/api/collections` (marked `hidden`), so filters in shared URLs
  keep working.
- **Hiding never changes results.** Search counts and the recommended ranking are
  the same in every view. Only the options offered differ. For example, *Reviewed
  first* is not offered in Standard, but the recommended order is unchanged. A
  feature's default filters (below) are the one thing that narrows a search, and
  they show as ordinary filter chips.
- **Views are not access control.** Anyone can choose any view, and every API
  endpoint is open to any caller. Use login, the allowlist and `AMIGO3_SITE_ACCESS`
  ([login](login.md)) for content that must not be public.

## Search defaults

A feature can also choose what each search tab starts with, under `defaults` in
`profiles.yaml`. The defaults apply in every view where that feature is on, so any
combination a user makes gets the same defaults as the preset with those features.
Profiles have no defaults of their own.

```yaml
features:
  reviews:
    defaults:
      genes:
        facet_groups: [review]      # show these facet groups without filtering first
      annotations:
        facet_groups: [review]
        # sort: agreement           # a sort option id
        # display: review           # a display preset id
        # filters: {species: [human]}  # applied on arrival, as filter chips
```

The only shipped default is this one: with AI reviews on, the review facet groups
for genes and annotations are shown straight away. The same holds in GO Central and
in *Standard + AI reviews*.

- **Combining:** when several features set defaults for the same collection, facet
  groups accumulate and filters merge by field. For sort and display, the feature
  later in `profiles.yaml` wins.
- **What gets applied:** only defaults the view can honor. A default that names a
  hidden field, sort or display, or a facet group with nothing left in it, is
  dropped. `/api/collections` serves the usable defaults as each collection's
  `defaults`.
- **Defaults vs the URL:** defaults apply only to values the URL leaves out. The
  search page writes a value into the URL only when it differs from the default.
  Removing a default filter writes `filters=[]`, so a reload or bookmark keeps it
  off. *Reset* returns to the defaults, not to an empty search.
- **Shared links:** a link only reproduces values it names. If a link names none,
  each viewer starts from their own view's defaults. Add `?profile=` to share the
  sender's starting point as well.

## How it is applied

- **Nav:** rendered on the server for each request (`BrowserFiles.page`).
- **Page scripts:** `/profile.js` begins with the request's resolved view
  (`AMIGO_PROFILE`). Scripts read it through `AmigoProfile.has(feature)` and
  `AmigoProfile.shows(kind, name)`.
- **Search configuration:** `/api/collections` returns each collection's facets,
  facet groups, columns, sorts, display presets and dashboard charts without the
  hidden fields. A hidden collection is marked `hidden: true`, and the search page
  leaves out its tab.
- **Detail tabs:** `AmigoTabs` hides tabs named `<page>.<tab>` in a feature's `tabs`
  list. Gene pages use `gene`, record pages their collection name. Tabs for related
  records of a hidden collection are left out.
- **Review content:** without `reviews`, `/api/genes/{id}` and the GO-CAM and family
  resource endpoints leave out review documents and blank the hidden fields. The
  pages then read as they do for a record nobody has reviewed.

## Adding to a profile

To hide something new, list it under a feature in `profiles.yaml`: collection names,
field names, `<page>.<tab>` tab ids or nav hrefs, and any search `defaults`. To add
a preset, add a profile with `label`, `description`, optional `extends` and
`features`. A test checks that every shipped default names a real option. Tests cover named profiles
rather than every combination (`tests/test_profiles.py`,
`tests/browser/test_profiles.py`). The rest of the suite runs in GO Central
(`tests/conftest.py`).

## Not yet covered

These are tracked in [#91](https://github.com/cmungall/amigo3/issues/91),
[#86](https://github.com/cmungall/amigo3/issues/86) and
[#5](https://github.com/cmungall/amigo3/issues/5).

- Defaults beyond search tabs: a starting search tab, pinned or grouped tabs, a
  starting gene-page tab.
- Users defining and saving their own presets and search defaults, rather than
  toggling the shipped features.
- Personal defaults for each account, possibly from go-site `users.yaml` (e.g. a
  curator's species, or a curator view for Noctua editors).
- Inline links to reports, projects and rules within record text (one `linkIf`
  helper, as #91 proposes).
- Reviewer-derived values in the *Cited reference status* facet.
- A server-side chat table allowlist for each profile.
- Saving the choice to an account rather than a browser cookie.
