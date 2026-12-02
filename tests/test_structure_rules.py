"""Rules that settle page numbers, titles and names, each on a small case."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from m2e.bookmeta import find_override, tidy_author
from m2e.stage2.furniture import Furniture, _assign_labels, _is_bare_folio
from m2e.stage2.structure import looks_like_names, number_from_contents


def _profile(labels: list[str]) -> SimpleNamespace:
    return SimpleNamespace(has_page_labels=True, page_labels=labels)


def test_unlabelled_opener_counts_back_from_the_next_page():
    fur = Furniture(labels=[], label_source="none")
    _assign_labels(fur, _profile(["", "", "", "2", "3", "", "5"]), 7)
    # page 1 has no label; neither does page 4. The front matter stays blank.
    assert fur.labels == ["", "", "1", "2", "3", "4", "5"]
    assert fur.filled_labels == 2


def test_counting_back_never_repeats_a_number_already_used():
    fur = Furniture(labels=[], label_source="none")
    # two unnumbered plates between pages 47 and 48
    _assign_labels(fur, _profile(["46", "47", "", "", "48"]), 5)
    assert fur.labels == ["46", "47", "", "", "48"]


def test_numbering_that_starts_over_begins_at_one_again():
    fur = Furniture(labels=[], label_source="none")
    # a second book bound in the same volume
    _assign_labels(fur, _profile(["66", "67", "", "", "2", "3"]), 6)
    assert fur.labels == ["66", "67", "", "1", "2", "3"]


def test_roman_front_matter_is_filled_from_its_folios():
    fur = Furniture(labels=[], label_source="none")
    fur.folios = {3: ("roman", 4), 5: ("roman", 6), 6: ("roman", 7)}
    _assign_labels(fur, _profile([""] * 8 + ["1", "2"]), 10)
    assert fur.labels[:8] == ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii"]
    assert fur.labels[8:] == ["1", "2"]


@pytest.mark.parametrize(
    ("text", "bare"),
    [("14", True), ("xiv", True), ("I", True), ("XIV", True), ("Xiv", False), ("14 Notes", False)],
)
def test_bare_folio(text, bare):
    assert _is_bare_folio(text) is bare


def test_chapter_number_comes_from_the_contents_entry():
    entry = "1. The Harbor Ledgers"
    # OCR read the display figure 1 as a capital I
    assert number_from_contents("I The Harbor Ledgers", entry) == "1. The Harbor Ledgers"
    assert number_from_contents("The Harbor Ledgers", entry) == "1. The Harbor Ledgers"
    # nothing to add, or nothing to go on
    assert number_from_contents("1. The Harbor Ledgers", entry) == "1. The Harbor Ledgers"
    assert number_from_contents("A Different Title", entry) == "A Different Title"
    assert number_from_contents("Introduction", "Introduction") == "Introduction"


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Ada Lovelace and Charles Babbage", True),
        ("J. A. Harbor-Ledger", True),
        ("Maria de la Cruz, Jean du Pont, and A. B. See IV", True),
        ("The Trials of the Gulf Coast", False),  # "of", "the" are not name words
        ("Dirty Dining?", False),
        ("Ledgers, 1850", False),
        ("Introduction", False),
    ],
)
def test_looks_like_names(text, names):
    assert looks_like_names(text) is names


@pytest.mark.parametrize(
    ("raw", "tidy"),
    [
        ("Harbor, Ada Lee, 1971-", "Ada Lee Harbor"),
        ("Ledger, River J", "River J. Ledger"),  # the initial gets its full stop back
        ("Ledger, River, editor.", "River Ledger"),
        ("Harbor, Ada Lee, 1971– author.", "Ada Lee Harbor"),
        ("Ada J_ Lovelace (editor)", "Ada J. Lovelace"),
        ("Lovelace, Ed", "Ed Lovelace"),  # a first name, not "ed." for editor
        ("Lovelace, Ada, 1815-1852", "Ada Lovelace"),
        ("Ada Lovelace", "Ada Lovelace"),
    ],
)
def test_catalogue_names_are_put_in_reading_order(raw, tidy):
    assert tidy_author(raw) == tidy


def test_override_matches_a_part_hash_or_the_folder_name(tmp_path):
    books = tmp_path / "books"
    books.mkdir()
    (books / "a.yaml").write_text("sha256: 0123456789ab\ntitle: By Hash\n", encoding="utf-8")
    (books / "b.yaml").write_text("folder: my-volume\ntitle: By Folder\n", encoding="utf-8")
    by_hash, path = find_override(books, ["ffff" * 16, "0123456789ab" + "0" * 52])
    assert by_hash["title"] == "By Hash" and path.endswith("a.yaml")
    by_folder, _ = find_override(books, ["ffff" * 16], "my-volume")
    assert by_folder["title"] == "By Folder"
    assert find_override(books, ["ffff" * 16], "other") == ({}, "")


# ---- what OCR does to a lone figure 1 ----------------------------------------------


def test_misread_note_number_is_accepted_only_when_it_is_due():
    from m2e.stage2.notes import ocr_number

    assert ocr_number("II See the harbor ledger", 11) == 11
    assert ocr_number("l2. A second source", 12) == 12
    assert ocr_number("1O See the archive", 10) == 10
    # the pronoun, and a number that is not the next one
    assert ocr_number("I have argued elsewhere", 7) == 0
    assert ocr_number("II See the harbor ledger", 12) == 0
    # a plain number is the ordinary rule's business
    assert ocr_number("11 See the harbor ledger", 11) == 0


def test_the_chapter_before_chapter_two_is_chapter_one():
    from m2e import model as M
    from m2e.stage2.structure import _first_chapter

    def sections(first_title: str, role: str = M.FRONT):
        return [
            M.Section("Preface", M.FRONT, 0, 1),
            M.Section(first_title, role, 2, 9),
            M.Section("2. The Market Letters", M.CHAPTER, 10, 19),
        ]

    lost = sections("The Harbor Ledgers")
    _first_chapter(lost)
    assert (lost[1].title, lost[1].role) == ("1. The Harbor Ledgers", M.CHAPTER)
    # an introduction before chapter 2 is an introduction
    intro = sections("Introduction", M.CHAPTER)
    _first_chapter(intro)
    assert intro[1].title == "Introduction"
    numbered = sections("1. The Harbor Ledgers", M.CHAPTER)
    _first_chapter(numbered)
    assert numbered[1].title == "1. The Harbor Ledgers"


def test_title_lines_are_joined_as_one_phrase_or_as_title_and_subtitle():
    from m2e.stage2.structure import _compose_title

    assert _compose_title("3", ["Ledgers, Letters,", "Archives", "A Harbor History"]) == (
        "3. Ledgers, Letters, Archives: A Harbor History"
    )
    assert _compose_title("", ["Imagining the Harbor", "in the Winter Season"]) == (
        "Imagining the Harbor in the Winter Season"
    )
    assert _compose_title("2", []) == "Chapter 2"


def test_placeholder_metadata_and_braced_file_names(tmp_path):
    from types import SimpleNamespace

    from m2e.bookmeta import _from_filename, build_config

    name = "A Title _ Its Subtitle{Ada Lovelace}(1996, Example University Press){123} source.pdf"
    assert _from_filename(name) == {
        "title": "A Title: Its Subtitle",
        "author": "Ada Lovelace",
        "date": "1996",
        "publisher": "Example University Press",
    }
    profile = SimpleNamespace(
        metadata={"title": "someTitle", "author": "someAuthor"}, sha256="0" * 64
    )
    cfg = build_config(name, profile, {})
    assert cfg.title == "A Title: Its Subtitle" and cfg.authors == ["Ada Lovelace"]
    assert cfg.slug == "lovelace-a-title"
