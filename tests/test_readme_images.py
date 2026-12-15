"""
tests/test_readme_images.py: the pictures the README shows are in the
repository, and every picture under docs/images/ is shown. Reads files only.
"""

import os
import re

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGES = os.path.join(BASE_DIR, "docs", "images")
PNG = b"\x89PNG\r\n\x1a\n"


def readme():
    with open(os.path.join(BASE_DIR, "README.md"), encoding="utf-8") as f:
        return f.read()


def links(text):
    return re.findall(r"!\[[^\]]+\]\((docs/images/[^)\s]+)\)", text)


def width(path):
    with open(path, "rb") as f:
        head = f.read(24)
    return int.from_bytes(head[16:20], "big") if head[:8] == PNG else None


def test_every_picture_the_readme_shows_is_a_png_in_the_repository():
    found = links(readme())
    assert found
    for link in found:
        path = os.path.join(BASE_DIR, link)
        assert os.path.isfile(path), link
        with open(path, "rb") as f:
            assert f.read(8) == PNG, link


def test_every_picture_under_docs_images_is_shown_in_the_readme():
    shown = {os.path.basename(l) for l in links(readme())}
    assert sorted(os.listdir(IMAGES)) == sorted(shown)


def test_the_screenshots_section_shows_the_three_new_screens_each_with_a_caption():
    text = readme()
    section = text[text.index("## Screenshots"):text.index("## The Pipeline screen")]
    names = ["main-model-picker.png", "settings-local-server.png", "pipeline-case-c-ophtho-002.png"]
    at = [section.index("](docs/images/%s)" % n) for n in names]
    assert at == sorted(at)
    for n in names:
        after = section[section.index("](docs/images/%s)" % n):].split("\n")
        assert after[1] == "" and after[2].startswith("*"), n
        assert width(os.path.join(IMAGES, n)) == 1280, n
    assert "made with a headless browser from the code in this repository" in section
    assert "no API key" in section
