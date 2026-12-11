"""A blur over the whole picture must not leave a sliver of the picture showing at any edge.

Browsers round where they paint a video's edges separately from the masks drawn over it, so these
use window sizes and zoom levels where the picture's edges fall between device pixels.
"""

import base64

import pytest

# Picture pixels that differ from the black behind the video by more than this count as showing.
LEAK_THRESHOLD = 24

_HIDE_CONTROLS = ".video-controls { display: none !important; }"

# Decodes both screenshots in the page, since the test environment has no image library.
_COUNT_DIFFERENT_PIXELS = """async ([withVideo, withoutVideo, [left, top, right, bottom], threshold]) => {
    const pixels = async (b64) => {
        const bitmap = await createImageBitmap(
            await (await fetch(`data:image/png;base64,${b64}`)).blob());
        const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
        const ctx = canvas.getContext('2d');
        ctx.drawImage(bitmap, 0, 0);
        return [ctx.getImageData(0, 0, bitmap.width, bitmap.height).data, bitmap.width, bitmap.height];
    };
    const [[a, width, height], [b]] = await Promise.all([pixels(withVideo), pixels(withoutVideo)]);
    let count = 0;
    for (let y = Math.max(top, 0); y < Math.min(bottom, height); y++) {
        for (let x = Math.max(left, 0); x < Math.min(right, width); x++) {
            const i = (y * width + x) * 4;
            const diff = Math.max(
                Math.abs(a[i] - b[i]), Math.abs(a[i + 1] - b[i + 1]), Math.abs(a[i + 2] - b[i + 2]));
            if (diff > threshold) count++;
        }
    }
    return count;
}"""


@pytest.fixture
def grid_content(seeded_demo_data):
    from core.models import Content

    # Its picture is near-white to the very edge, so any uncovered pixel stands out against black.
    return Content.objects.get(title="Admin Review Warmup")


def _case(width, height, scale):
    return pytest.param(
        (width, height),
        marks=pytest.mark.browser_context_args(device_scale_factor=scale),
        id=f"{width}x{height}-x{scale}",
    )


# Combinations where a blur leaked picture at some point. Any layout change moves the picture's
# edges, so these span desktop and phone layouts and several zoom levels.
@pytest.mark.parametrize(
    "viewport",
    [
        _case(577, 997, 1.25),
        _case(577, 997, 1.75),
        _case(641, 361, 1.25),
        _case(641, 361, 1.75),
        _case(1316, 354, 1.1),
        _case(1367, 446, 1.25),
        _case(963, 310, 1.33),
        _case(445, 658, 1.33),
    ],
)
def test_a_full_frame_blur_covers_every_edge(page, open_player, grid_content, viewport):
    open_player(grid_content, viewport={"width": viewport[0], "height": viewport[1]})
    page.add_style_tag(content=_HIDE_CONTROLS)
    page.evaluate(
        """() => {
            window.videoPlayer.loadData({annotations: [{
                id: 1, type: 'blur', start: 0, end: 999999,
                positions: [{time: 0, x: 0, y: 0, width: 100, height: 100}],
            }]});
            window.videoPlayer.setCurrentTime(1);
        }"""
    )
    mask = page.locator("#blur-mask-1")
    mask.wait_for(state="attached")
    # Opaque so that anything visible past its edges can only be the picture.
    mask.evaluate("el => { el.style.background = 'black'; }")
    page.wait_for_function(
        """() => {
            const video = document.querySelector('video');
            return !video.seeking && video.readyState >= 2 && video.currentTime === 1;
        }"""
    )

    # Every device pixel the picture touches, and nothing else: just outside it the blur's soft
    # edge smears blurred picture over the letterbox, which reveals nothing. Whole-page screenshots,
    # because WebKit resamples a screenshot clipped at a fractional position, blending its edges.
    picture = page.evaluate(
        """() => {
            const r = document.querySelector('.video-frame').getBoundingClientRect();
            const dpr = devicePixelRatio;
            return [Math.floor(r.left * dpr), Math.floor(r.top * dpr),
                    Math.ceil(r.right * dpr), Math.ceil(r.bottom * dpr)];
        }"""
    )
    with_video = page.screenshot()
    page.locator("video").evaluate("el => { el.style.visibility = 'hidden'; }")
    without_video = page.screenshot()

    leaked = page.evaluate(
        _COUNT_DIFFERENT_PIXELS,
        [
            base64.b64encode(with_video).decode(),
            base64.b64encode(without_video).decode(),
            picture,
            LEAK_THRESHOLD,
        ],
    )
    assert leaked == 0, f"{leaked} picture pixels show past the blur's edges"
