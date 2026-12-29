"""PANTHER trees on family pages and the gene page Evolution tab."""

import re

import pytest
from playwright.sync_api import expect


@pytest.fixture
def evolution_page(browser, panther_url):
    context = browser.new_context(base_url=panther_url, viewport={"width": 1440, "height": 1000})
    errors = []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield page
    context.close()
    assert not errors, "Browser JavaScript errors: " + "; ".join(errors)


def test_gene_evolution_tab_lists_relatives_comparison_and_tree(evolution_page):
    page = evolution_page
    page.goto("/genes/HGNC:1#evolution")
    panel = page.get_by_role("tabpanel", name="Evolution (1)")
    expect(panel.get_by_role("link", name="OFFICIAL FAMILY NAME").first).to_have_attribute(
        "href", "/families/PANTHER%3APTHR00001"
    )
    relatives = panel.locator("#relatives-table")
    expect(relatives.locator("tbody tr")).to_have_count(4)
    first = relatives.locator("tbody tr").first
    expect(first).to_contain_text("test1")
    expect(first).to_contain_text("LDO")
    expect(first).to_contain_text("speciation · Opisthokonts")
    panel.get_by_role("button", name="Paralogs (1)").click()
    expect(relatives.locator("tbody tr")).to_have_count(1)
    expect(relatives).to_contain_text("GENE2")
    expect(relatives).to_contain_text("duplication")
    # Comparison: the fission yeast ortholog is an IBA seed with experimental evidence.
    comparison = panel.locator("#comparison-table")
    expect(comparison.locator("thead th")).to_have_count(3)
    expect(comparison.locator("thead")).to_contain_text("test1")
    expect(comparison.locator(".seed-mark").first).to_be_visible()
    kinase = comparison.locator("tbody tr").filter(has_text="kinase activity").first
    expect(kinase.locator(".evidence-badge.experimental")).to_have_count(2)
    # The compact tree opens on this gene.
    tree = panel.locator("#gene-tree")
    expect(tree.locator(".tree-scroll svg")).to_be_visible()
    expect(tree.locator(".tree-details h3")).to_have_text("GENE1")
    expect(tree.locator("text[font-weight='700']")).to_contain_text("GENE1")
    expect(panel.locator("#iba-nodes")).to_contain_text("PTN800000")


def test_ptn_link_from_iba_core_function_opens_the_node_in_the_family_tree(evolution_page):
    page = evolution_page
    page.goto("/genes/HGNC:2")
    card = page.locator("#core-function-iba")
    link = card.get_by_role("link", name="PANTHER:PTN800000")
    expect(link).to_have_attribute("href", "/panther/PTN800000")
    expect(card).to_contain_text("speciation, Opisthokonts in")
    link.click()
    expect(page).to_have_url(re.compile(r"/families/PANTHER:PTHR00001\?node=PTN800000#tree$"))
    tree = page.locator("#family-tree")
    expect(tree.locator(".tree-details h3")).to_have_text("Speciation")
    expect(tree.locator(".tree-details")).to_contain_text("PTN800000")
    expect(tree.locator(".tree-details")).to_contain_text("kinase activity")


def test_family_tree_columns_keyboard_and_table(evolution_page):
    page = evolution_page
    page.goto("/families/PANTHER:PTHR00001")
    expect(page.get_by_role("tab").first).to_have_text("Tree (5)")
    page.get_by_role("tab", name="Tree (5)").click()
    tree = page.locator("#family-tree")
    expect(tree.locator(".tree-scroll svg")).to_be_visible()
    expect(tree.locator(".tree-status")).to_contain_text("5 genes in the tree")
    # IBA columns: clicking one reports where it was gained or lost and shades inheriting rows.
    tree.locator('[data-column="GO:0016301"]').click()
    expect(tree.locator(".tree-status")).to_contain_text("where “kinase activity” was gained or lost")
    expect(tree.locator('[data-column="GO:0016301"]')).to_have_attribute("aria-pressed", "true")
    # NOT on GENE2 for protein kinase activity is drawn as a cross.
    expect(tree.locator("path title").filter(has_text="protein kinase activity: NOT")).to_have_count(1)
    scroll = tree.locator(".tree-scroll")
    scroll.focus()
    page.keyboard.press("Home")
    expect(tree.locator(".tree-details h3")).to_have_text("Speciation")
    page.keyboard.press("ArrowDown")
    expect(tree.locator(".tree-details h3")).to_have_text("Duplication")
    page.keyboard.press("Enter")
    expect(tree.locator(".tree-status")).to_contain_text("1 clades collapsed")
    page.keyboard.press("Enter")
    page.keyboard.press("ArrowDown")
    expect(tree.locator(".tree-details h3")).to_have_text("GENE1")
    tree.locator(".tree-search").fill("pombe")
    expect(tree.locator(".tree-status")).to_contain_text("2 matches")
    tree.get_by_text("Tree as a table").click()
    expect(tree.locator(".tree-table tbody tr")).to_have_count(7)
    with page.expect_download() as download:
        tree.get_by_role("button", name="SVG").click()
    assert download.value.suggested_filename == "PANTHER_PTHR00001-tree.svg"


def test_tree_only_family_has_tree_and_overview_only(evolution_page):
    page = evolution_page
    page.goto("/families/PANTHER:PTHR00002")
    expect(page.get_by_role("tab")).to_have_text(["Tree (2)", "Overview", "Sources (0)"])
    page.get_by_role("tab", name="Overview").click()
    expect(page.locator("#overview")).to_contain_text("record comes from the PANTHER tree alone")
    page.get_by_role("tab", name="Tree (2)").click()
    expect(page.locator("#family-tree .tree-status")).to_contain_text("2 genes in the tree")


def test_enter_on_a_focused_gene_link_opens_that_gene(evolution_page):
    page = evolution_page
    page.goto("/families/PANTHER:PTHR00001")
    page.get_by_role("tab", name="Tree (5)").click()
    link = page.locator('#family-tree .tree-scroll a[href="/genes/HGNC%3A2"]')
    link.focus()
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"/genes/HGNC:2$|/genes/HGNC%3A2$"))


def test_expanded_clades_do_not_keep_their_collapsed_row(evolution_page):
    """Collapse B, expand it, then collapse A before it: B's old row must not shade C's first gene."""
    page = evolution_page
    page.goto("/families/PANTHER:PTHR00001")
    page.get_by_role("tab", name="Tree (5)").click()
    expect(page.locator("#family-tree .tree-scroll svg")).to_be_visible()
    shaded = page.evaluate(
        """() => {
        const leaf = (id, parent) => ({id, parent, leaf: true, symbol: id, gene_id: '', species: '', event: ''});
        const inner = (id, parent, event) => ({id, parent, leaf: false, event, taxon_range: ''});
        const data = {
          family: {id: 'PANTHER:PTHR0', name: 'Synthetic'},
          nodes: [inner('R', '', 'speciation'), inner('A', 'R', 'duplication'), leaf('a1', 'A'), leaf('a2', 'A'),
                  leaf('a3', 'A'), inner('B', 'R', 'speciation'), leaf('b1', 'B'), leaf('b2', 'B'),
                  inner('C', 'R', 'speciation'), leaf('c1', 'C'), leaf('c2', 'C')],
          columns: [{id: 'GO:1', label: 'Gained at B', aspect: 'F', kind: 'iba', gain_nodes: ['B'], loss_nodes: []}],
          cells: {},
        };
        const el = document.createElement('div');
        document.body.append(el);
        const tree = AmigoTree.mount(el, data);
        tree.state.collapsed.add('B'); tree.render();
        tree.state.collapsed.delete('B'); tree.state.collapsed.add('A'); tree.render();
        tree.state.column = 'GO:1'; tree.render();
        const fill = getComputedStyle(el).getPropertyValue('--tree-gain-shade').trim();
        return [...el.querySelectorAll('.tree-scroll svg > rect')].filter(r => r.getAttribute('fill') === fill).length;
    }"""
    )
    assert shaded == 2  # b1 and b2 only
