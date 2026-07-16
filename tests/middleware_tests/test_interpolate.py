import pytest

import bibtexparser
from bibtexparser.middlewares.enclosing import RemoveEnclosingMiddleware
from bibtexparser.middlewares.interpolate import ResolveStringReferencesMiddleware
from bibtexparser.splitter import Splitter

bibtex_string = """
@string{test_note = "This is a test note."}

@article{test_article,
  author  = "Smith, John",
  title   = "A Test Article",
  journal = "Journal of Testing",
  year    = "2022",
  note    = test_note
}

"""


def test_string_interpolation_middleware_interpolates_string():
    original_lib = Splitter(bibtex_string).split()

    # Prerequisite
    assert original_lib.entries_dict["test_article"].fields_dict["note"].value == "test_note"

    # Apply middleware
    m = ResolveStringReferencesMiddleware(allow_inplace_modification=False)
    changed_library = m.transform(original_lib)

    assert original_lib is not changed_library
    assert (
        changed_library.entries_dict["test_article"].fields_dict["note"].value
        == '"This is a test note."'
    )


def test_string_interpolation_is_case_insensitive():
    bibtex = """
    @string{lowercase = "Lower Case Note."}
    @string{UPPERCASE = "Upper Case Note."}

    @article{test_article,
      note    = LOWERCASE,
      comment = uppercase
    }
    """
    library = Splitter(bibtex).split()

    m = ResolveStringReferencesMiddleware()
    library = m.transform(library)

    fields = library.entries_dict["test_article"].fields_dict
    assert fields["note"].value == '"Lower Case Note."'
    assert fields["comment"].value == '"Upper Case Note."'


def test_warning_is_raised_if_enclosings_are_removed():
    original_lib = Splitter(bibtex_string).split()
    m = RemoveEnclosingMiddleware(allow_inplace_modification=False)
    no_enclosing_library = m.transform(original_lib)

    with pytest.warns(UserWarning) as record:
        m = ResolveStringReferencesMiddleware(allow_inplace_modification=False)
        m.transform(no_enclosing_library)

    assert len(record) == 1
    assert "RemoveEnclosing" in record[0].message.args[0]


def test_parse_string_resolves_concatenation_end_to_end():
    """Issue #396 expressions resolve before enclosing removal and survive a round trip."""
    bibtex = """
    @string{jan = "Jan."}
    @inbook{inbook-full,
      month = 10 # "~" # jan
    }
    """

    library = bibtexparser.parse_string(bibtex)

    assert library.entries[0]["month"] == "10~Jan."
    written = bibtexparser.write_string(library)
    assert "month = {10~Jan.}" in written
    assert bibtexparser.parse_string(written).entries[0]["month"] == "10~Jan."


def test_parse_string_resolves_literal_concatenation_without_mangling_quotes():
    """A quoted expression is multiple tokens, not one enclosing pair around the whole value."""
    bibtex = '@inbook{key, title = "hello" # " " # "world"}'

    library = bibtexparser.parse_string(bibtex)

    assert library.entries[0]["title"] == "hello world"


def test_unresolvable_concatenation_is_preserved_end_to_end():
    """An unknown macro must not cause partial resolution or enclosing-related corruption."""
    expression = '"prefix" # unknown_macro # "suffix"'
    library = bibtexparser.parse_string(f"@inbook{{key, note = {expression}}}")

    assert library.entries[0]["note"] == expression
    written = bibtexparser.write_string(library)
    assert f"note = {expression}" in written
    assert bibtexparser.parse_string(written).entries[0]["note"] == expression


def test_concatenated_string_definitions_resolve_recursively():
    """String references may themselves contain concatenations and chained references."""
    bibtex = """
    @string{base = "Base"}
    @string{derived = base # " value"}
    @inbook{key,
      title = derived,
      note = derived # "!"
    }
    """

    library = bibtexparser.parse_string(bibtex)

    assert library.entries[0]["title"] == "Base value"
    assert library.entries[0]["note"] == "Base value!"
    assert 'derived = base # " value"' in bibtexparser.write_string(library)


def test_cyclic_string_concatenation_is_preserved():
    """Cyclic definitions are unresolved data, not a recursion error or partial value."""
    bibtex = """
    @string{first = second # " one"}
    @string{second = first # " two"}
    @inbook{key, title = first # "!"}
    """

    library = bibtexparser.parse_string(bibtex)

    assert library.entries[0]["title"] == 'first # "!"'
