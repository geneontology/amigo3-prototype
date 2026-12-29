"""Currency chemicals: ubiquitous cofactors and small molecules that link unrelated reactions.

One list serves reaction neighbors, the megamodel network and model neighborhoods.
CURATED holds exact Rhea participant IDs (major microspecies at pH 7.3), not ChEBI
classes, so nothing is excluded by ontology expansion. Reaction neighbors also
treat any chemical in at least CONNECTIVITY_THRESHOLD reactions as currency: a
cheap, inspectable rule whose false positives (2-oxoglutarate, UDP) the page
shows as chips the reader can switch back on.
"""

from __future__ import annotations

CURATED = {
    "CHEBI:15377": "water",
    "CHEBI:15378": "H+",
    "CHEBI:15379": "O2",
    "CHEBI:16526": "CO2",
    "CHEBI:18367": "phosphate",
    "CHEBI:24636": "proton",
    "CHEBI:29101": "Na+",
    "CHEBI:29103": "K+",
    "CHEBI:29108": "Ca2+",
    "CHEBI:30616": "ATP",
    "CHEBI:456216": "ADP",
    "CHEBI:456215": "AMP",
    "CHEBI:57540": "NAD+",
    "CHEBI:57945": "NADH",
    "CHEBI:58349": "NADP+",
    "CHEBI:57783": "NADPH",
    "CHEBI:43474": "hydrogenphosphate",
    "CHEBI:33019": "diphosphate",
    "CHEBI:28938": "NH4+",
    "CHEBI:16240": "H2O2",
    "CHEBI:57287": "CoA",
    "CHEBI:57692": "FAD",
    "CHEBI:58307": "FADH2",
    "CHEBI:37565": "GTP",
    "CHEBI:58189": "GDP",
    "CHEBI:59789": "S-adenosyl-L-methionine",
    "CHEBI:57856": "S-adenosyl-L-homocysteine",
}
CONNECTIVITY_THRESHOLD = 400


def currency_chemicals(db) -> dict[str, dict]:
    """Every currency chemical in this build, with why: curated, highly connected or both."""
    degrees = dict(
        db.execute(
            """SELECT chemical_id, count(DISTINCT reaction_id) FROM reaction_participants
            GROUP BY 1 HAVING count(DISTINCT reaction_id) >= ? OR list_contains(?, chemical_id)""",
            [CONNECTIVITY_THRESHOLD, sorted(CURATED)],
        ).fetchall()
    )
    result = {}
    for identifier, degree in degrees.items():
        reasons = []
        if identifier in CURATED:
            reasons.append("curated")
        if degree >= CONNECTIVITY_THRESHOLD:
            reasons.append("connectivity")
        result[identifier] = {"reasons": reasons, "reaction_count": degree}
    return result
