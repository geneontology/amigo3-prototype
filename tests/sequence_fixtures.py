"""A stand-in for the UniProt and InterPro REST APIs, shaped like their real responses.

``GENE1`` (UniProtKB P00001, HGNC:1 in the shared catalog) has one reviewed and one
unreviewed identical entry and one InterPro entry (a kinase domain whose InterPro2GO
term, kinase activity, is broader than PAN-GO's protein kinase activity).

UniParc has neither ``UNKNOWN`` nor ``DOMAIN_ONLY``. At the stand-in EBI Job Dispatcher,
InterProScan places ``UNKNOWN`` in PTHR00001:SF1, grafted at the duplication node
PTN800001 (protein kinase activity), with the kinase domain; ``DOMAIN_ONLY`` has the
kinase domain and an unintegrated Pfam signature but no PANTHER family. BLAST of
``UNKNOWN`` finds P00001. Field names follow real InterProScan 5 and NCBI BLAST JSON
(tests/fixtures/sequences holds real outputs).
"""

from __future__ import annotations

import httpx

from amigo3.sequences import SequenceServices, checksum

GENE1 = "MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEKAVQVKVKALPDAQFEVVHSLAKWKRQTLGQHDFSAGEGLYTHMKALRPDEDRLSPLHSVYVDQWDWERVMGDGERQFSTLKSTVEAIWAGIKATEAAVSEEFGLAPFLPDQIHFVHSQELLSRYPDLDAKGRERAIAKDLGAVFLVGIGGKLSDGHRHDVRAPDYDDWUAAPPTAKPLLAEFQR"
UNKNOWN = "MSTNPKPQRKTKRNTNRRPQDVKFPGGGQIVGGVYLLPRRGPRLGVRATRKTSERSQPRGRRQPIPKARRPEGRTWAQPGYPWPLYGNEGCGWAGWLLSPRGSRPSWGPTDPRRRSRNLGKVIDTLTCGFADLMGYIPLVGAPLGGAARALAHGVRVLEDGVNYATGNLPGCSFSIFLLALLSCLTVPASA"
DOMAIN_ONLY = "MADEUPSEQWITHAKINASEDOMAINONLYKLGEGTYGVVYKARNKLTGEVVALKKIRLDTETEGVPSTAIREISLLKELNHPNIVKLLDVIHTENKLYLVFEFLHQDLKKFMDASALTGIPLPLIKSYLFQLLQGLAFCHSHRVLHRDLKPQNLLINTEGAIKLADFGLARAFGVPVRTYTHEVVTLWYRAPEILLGCKYYSTAVDIWSLGCIFAEMVTRRALFPGDSEIDQLFRIFRTLGTPDEVVWPGVTSMPDYKPSFPKWARQDFSKVVPPLDEDGRSLLSQMLHYDPNKRISAKAALAHPFFQDVTKPVPHLRL"
UPI = "UPI0000000001"


def entry(accession: str, reviewed: bool, organism: str, taxon: int) -> dict:
    return {
        "entryType": "UniProtKB reviewed (Swiss-Prot)" if reviewed else "UniProtKB unreviewed (TrEMBL)",
        "primaryAccession": accession,
        "uniProtkbId": f"{accession}_TEST",
        "annotationScore": 5.0 if reviewed else 1.0,
        "organism": {"scientificName": organism, "taxonId": taxon},
        "genes": [{"geneName": {"value": "GENE1"}}],
        "proteinDescription": {"recommendedName": {"fullName": {"value": "Gene one protein"}}},
        "uniProtKBCrossReferences": [
            {
                "database": "PANTHER",
                "id": "PTHR00001",
                "properties": [{"key": "EntryName", "value": "OFFICIAL FAMILY NAME"}],
            },
            {
                "database": "PANTHER",
                "id": "PTHR00001:SF1",
                "properties": [{"key": "EntryName", "value": "SUBFAMILY SF1"}],
            },
        ],
    }


DOMAIN = {
    "metadata": {
        "accession": "IPR000719",
        "name": "Protein kinase domain",
        "type": "domain",
        "go_terms": [{"identifier": "GO:0016301", "name": "kinase activity", "category": {"code": "F"}}],
    },
    "proteins": [
        {"accession": "p00001", "entry_protein_locations": [{"fragments": [{"start": 10, "end": 120}]}]}
    ],
}


class FakeServices:
    """A mock transport for SequenceServices that counts calls and can be made to fail."""

    def __init__(self):
        self.calls: list[str] = []
        self.fail = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        if self.fail:
            return httpx.Response(503, text="Service unavailable")
        path, query = request.url.path, request.url.params.get("query", "")
        if path == "/uniparc/search":
            hits = [{"uniParcId": UPI, "sequence": {"value": GENE1}}] if checksum(GENE1) in query else []
            return httpx.Response(200, json={"results": hits})
        if path == "/uniprotkb/search":
            reviewed = query.endswith("reviewed:true")
            results = (
                [entry("P00001", True, "Homo sapiens", 9606)]
                if reviewed
                else [entry("A0A001", False, "Pan troglodytes", 9598)]
            )
            return httpx.Response(
                200,
                json={"results": results},
                headers={"x-total-results": "1", "x-uniprot-release": "2026_04"},
            )
        if path == "/interpro/api/entry/interpro/protein/uniprot/P00001/":
            return httpx.Response(200, json={"count": 1, "results": [DOMAIN]})
        return httpx.Response(404, json={"detail": "not mocked"})

    def services(self) -> SequenceServices:
        client = httpx.Client(transport=httpx.MockTransport(self.handle))
        return SequenceServices(
            client, uniprot="https://rest.uniprot.org", interpro="https://www.ebi.ac.uk/interpro/api"
        )


def ips_match(library, accession, entry=None, locations=((10, 120),), **extra):
    """One InterProScan 5 JSON match."""
    return {
        "signature": {
            "accession": accession,
            "name": extra.pop("signature_name", accession),
            "signatureLibraryRelease": {
                "library": library,
                "version": "19.0" if library == "PANTHER" else "37.0",
            },
            "entry": entry,
        },
        "locations": [
            {"start": a, "end": b, "location-fragments": [{"start": a, "end": b}]} for a, b in locations
        ],
        **extra,
    }


KINASE_ENTRY = {
    "accession": "IPR000719",
    "name": "Prot_kinase_dom",
    "description": "Protein kinase domain",
    "type": "DOMAIN",
    "goXRefs": [
        {
            "id": "GO:0016301",
            "name": "kinase activity",
            "databaseName": "GO",
            "category": "MOLECULAR_FUNCTION",
        }
    ],
}
INTERPROSCAN = {
    UNKNOWN: [
        ips_match(
            "PANTHER",
            "PTHR00001",
            locations=((1, 190),),
            signature_name="OFFICIAL FAMILY NAME",
            **{
                "model-ac": "PTHR00001:SF1",
                "name": "SUBFAMILY SF1",
                "score": 291.6,
                "evalue": 8.8e-84,
                "graftPoint": "PTN800001",
                "proteinClass": None,
                "goXRefs": [],
            },
        ),
        ips_match("PFAM", "PF00069", KINASE_ENTRY, locations=((12, 118),)),
    ],
    DOMAIN_ONLY: [
        ips_match("PFAM", "PF00069", KINASE_ENTRY, locations=((25, 280),)),
        ips_match("PFAM", "PF99999", None, locations=((290, 320),), signature_name="DUF9999"),
    ],
}
BLAST = {
    UNKNOWN: {
        "query_len": len(UNKNOWN),
        "hits": [
            {
                "hit_acc": "P00001",
                "hit_id": "P00001_TEST",
                "hit_uni_de": "Gene one protein",
                "hit_uni_os": "Homo sapiens",
                "hit_uni_gn": "GENE1",
                "hit_len": 200,
                "hit_hsps": [
                    {"hsp_identity": 41.5, "hsp_expect": 1e-40, "hsp_query_from": 3, "hsp_query_to": 180}
                ],
            }
        ],
    }
}


class FakeEbi:
    """EBI Job Dispatcher: jobs run for ``polls`` status checks, then finish (or fail)."""

    def __init__(self, polls: int = 1):
        self.polls, self.jobs, self.calls, self.block = polls, {}, [], False

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        tool, action, *rest = request.url.path.removeprefix("/Tools/services/rest/").split("/")
        if action == "run":
            if self.block:
                return httpx.Response(
                    400, text="<error><description>You have been temporarily blocked</description></error>"
                )
            form = dict(httpx.QueryParams(request.content.decode()))
            assert form["email"] == "curator@example.org"
            job = f"{tool}-R{len(self.jobs)}"
            self.jobs[job] = {"sequence": form["sequence"], "polls": 0}
            return httpx.Response(200, text=job)
        job = self.jobs[rest[0]]
        if action == "status":
            job["polls"] += 1
            return httpx.Response(200, text="FINISHED" if job["polls"] > self.polls else "RUNNING")
        sequence = job["sequence"]
        if tool == "iprscan5":
            matches = INTERPROSCAN.get(sequence, [])
            return httpx.Response(
                200, json={"interproscan-version": "5.77-108.0", "results": [{"matches": matches}]}
            )
        return httpx.Response(200, json=BLAST.get(sequence, {"query_len": len(sequence), "hits": []}))

    def runner(self, path, poll_seconds: float = 0.05):
        from amigo3.sequence_jobs import EbiDispatcher, JobRunner, JobStore, SequenceSettings

        client = httpx.Client(transport=httpx.MockTransport(self.handle))
        settings = SequenceSettings(ebi_email="curator@example.org")
        return JobRunner(
            JobStore(path), settings, EbiDispatcher(settings.ebi_email, client), poll_seconds=poll_seconds
        )
