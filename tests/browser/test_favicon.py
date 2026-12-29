"""The page's SVG favicon loads and follows the browser's colour scheme."""

import pytest

# The favicon's disc fill, sampled clear of the graph mark and the "3" badge.
DISC = """async href => {
    const image = new Image();
    image.src = href;
    await image.decode();
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 32;
    const context = canvas.getContext('2d');
    context.drawImage(image, 0, 0, 32, 32);
    return Array.from(context.getImageData(20, 15, 1, 1).data.slice(0, 3));
}"""


@pytest.mark.parametrize("scheme,fill", [("light", [255, 255, 255]), ("dark", [0, 23, 79])])
def test_favicon_follows_colour_scheme(page, scheme, fill):
    page.emulate_media(color_scheme=scheme)
    page.goto("/")
    href = page.locator('link[rel="icon"][type="image/svg+xml"]').get_attribute("href")
    assert page.evaluate(DISC, href) == fill
