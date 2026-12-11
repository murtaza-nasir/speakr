"""Markdown features of the Word download that no test read (src/services/document.py).

A mutation run found them: the heading levels other than 2, bullets written
with an asterisk, the indent of a nested list item, block quotes, italics
written with underscores, a paragraph after a closed code block and a table
written without outer pipes.
"""

from docx.shared import Pt, RGBColor

from src.services.document import new_document, process_markdown_to_docx


def _render(markdown):
    doc = new_document()
    process_markdown_to_docx(doc, markdown)
    return doc


def test_each_heading_level_gets_its_own_style():
    doc = _render("# One\n## Two\n### Three\n#### Four")
    assert [(p.style.name, p.text) for p in doc.paragraphs] == [
        ("Heading 1", "One"), ("Heading 2", "Two"), ("Heading 3", "Three"), ("Heading 4", "Four")]


def test_list_items_are_indented_by_their_depth():
    doc = _render("* star\n- dash\n - one space in\n    - four spaces in\n1. first\n  2. nested number")
    assert [(p.style.name, p.text, p.paragraph_format.left_indent) for p in doc.paragraphs] == [
        ("List Bullet", "star", None),
        ("List Bullet", "dash", None),
        ("List Bullet", "one space in", Pt(10)),
        ("List Bullet", "four spaces in", Pt(40)),
        ("List Number", "first", None),
        ("List Number", "nested number", Pt(20)),
    ]


def test_a_block_quote_is_an_indented_grey_paragraph_with_its_formatting():
    [quote] = _render("> said _twice_ over").paragraphs
    assert quote.text == "said twice over"
    assert quote.paragraph_format.left_indent == Pt(30)
    assert [(r.text, r.italic) for r in quote.runs] == [("said ", None), ("twice", True), (" over", None)]
    assert all(r.font.color.rgb == RGBColor(100, 100, 100) for r in quote.runs)


def test_a_paragraph_after_a_code_block_is_text_again():
    code, after = _render("```\nprint(1)\n```\nAfter the code").paragraphs
    assert (code.text, code.runs[0].font.name) == ("print(1)", "Courier New")
    assert (after.text, after.runs[0].font.name) == ("After the code", None)


def test_a_table_without_outer_pipes_keeps_its_first_column():
    doc = _render("A | B\n--- | ---\n1 | 2")
    assert [[cell.text for cell in row.cells] for row in doc.tables[0].rows] == [["A", "B"], ["1", "2"]]
    assert doc.paragraphs == []
