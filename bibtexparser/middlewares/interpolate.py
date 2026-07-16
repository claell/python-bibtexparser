import warnings
from collections.abc import Callable
from copy import deepcopy
from typing import Any

from bibtexparser.library import Library
from bibtexparser.model import Entry
from bibtexparser.model import Field

from .enclosing import REMOVED_ENCLOSING_KEY
from .middleware import LibraryMiddleware


def _value_is_nonstring_or_enclosed(value: Any) -> bool:
    """Check if value is an int or enclosed in curly braces."""
    if not isinstance(value, str):
        return True
    if value.startswith('"') and value.endswith('"'):
        return True
    if value.startswith("{") and value.endswith("}"):
        return True
    return False


def _is_escaped(value: str, index: int) -> bool:
    """Return whether the character at ``index`` follows an odd backslash run."""
    preceding_backslashes = 0
    index -= 1
    while index >= 0 and value[index] == "\\":
        preceding_backslashes += 1
        index -= 1
    return preceding_backslashes % 2 == 1


def _split_concatenation(value: str) -> list[str] | None:
    """Split a valid top-level BibTeX concatenation into its field tokens.

    Hash characters inside quoted or brace-balanced strings are content. A
    malformed quote or brace structure is not interpreted as an expression.
    """
    tokens: list[str] = []
    token_start = 0
    brace_depth = 0
    in_quotes = False
    found_separator = False

    for index, char in enumerate(value):
        if char == '"' and brace_depth == 0 and not _is_escaped(value, index):
            in_quotes = not in_quotes
        elif not in_quotes and char == "{":
            brace_depth += 1
        elif not in_quotes and char == "}":
            brace_depth -= 1
            if brace_depth < 0:
                return None
        elif not in_quotes and brace_depth == 0 and char == "#":
            found_separator = True
            tokens.append(value[token_start:index].strip())
            token_start = index + 1

    if not found_separator or in_quotes or brace_depth != 0:
        return None

    tokens.append(value[token_start:].strip())
    return tokens


def _literal_content(token: str) -> str | None:
    """Return the content of one fully quoted or brace-balanced field token."""
    if len(token) < 2:
        return None

    if token.startswith('"'):
        for index in range(1, len(token)):
            if token[index] == '"' and not _is_escaped(token, index):
                return token[1:index] if index == len(token) - 1 else None
        return None

    if token.startswith("{"):
        depth = 0
        for index, char in enumerate(token):
            if char == "{" and not _is_escaped(token, index):
                depth += 1
            elif char == "}" and not _is_escaped(token, index):
                depth -= 1
                if depth == 0:
                    return token[1:index] if index == len(token) - 1 else None
                if depth < 0:
                    return None
    return None


def _resolve_concatenation(
    tokens: list[str], resolve_reference: Callable[[str], str | None]
) -> str | None:
    """Resolve field tokens, returning ``None`` rather than a partial value on failure."""
    resolved: list[str] = []
    for token in tokens:
        literal = _literal_content(token)
        if literal is not None:
            resolved.append(literal)
        elif token.isdigit():
            resolved.append(token)
        elif token:
            referenced = resolve_reference(token)
            if referenced is None:
                return None
            resolved.append(referenced)
        else:
            return None
    return "".join(resolved)


class ResolveStringReferencesMiddleware(LibraryMiddleware):
    """Replace strings references with their values."""

    # docstr-coverage: inherited
    def __init__(self, allow_inplace_modification: bool = True):
        super().__init__(allow_inplace_modification)

    # docstr-coverage: inherited
    @classmethod
    def metadata_key(cls) -> str:
        return "ResolveStringReferences"

    # docstr-coverage: inherited
    def transform(self, library: Library) -> Library:
        if not self.allow_inplace_modification:
            library = deepcopy(library)

        # BibTeX string keys are case-insensitive; later definitions win.
        string_values = {key.lower(): s.value for key, s in library.strings_dict.items()}

        def resolve_reference_content(
            key: str, resolving: frozenset[str] = frozenset()
        ) -> str | None:
            """Resolve one string definition recursively while rejecting cycles."""
            normalized_key = key.lower()
            if normalized_key in resolving:
                return None
            try:
                value = string_values[normalized_key]
            except KeyError:
                return None

            concatenation = _split_concatenation(value)
            if concatenation is not None:
                next_resolving = resolving | {normalized_key}
                return _resolve_concatenation(
                    concatenation,
                    lambda reference: resolve_reference_content(reference, next_resolving),
                )

            literal = _literal_content(value)
            if literal is not None:
                return literal
            if value.isdigit():
                return value
            return resolve_reference_content(value, resolving | {normalized_key})

        # Concatenated definitions must remain expressions when the library is written.
        # Otherwise RemoveEnclosingMiddleware can mistake their first and last quotes for
        # one enclosing pair around the complete expression.
        for string in library.strings:
            if _split_concatenation(string.value) is not None:
                string.enclosing = "no-enclosing"

        entry: Entry
        raised_enclosing_warning = False
        for entry in library.entries:
            resolved_fields = list()
            if not raised_enclosing_warning and REMOVED_ENCLOSING_KEY in entry.parser_metadata:
                raised_enclosing_warning = True
                warnings.warn(
                    (
                        "The RemoveEnclosingMiddleware must not run before "
                        "the ResolveStringReferencesMiddleware. "
                        "We continue, but string interpolation is likely to fail, "
                        "or to be too aggressive (i.e., replace too many strings)."
                    ),
                    UserWarning,
                )

            field: Field
            for field in entry.fields:
                if isinstance(field.value, str):
                    concatenation = _split_concatenation(field.value)
                    if concatenation is not None:
                        joined = _resolve_concatenation(
                            concatenation, resolve_reference_content
                        )
                        if joined is None:
                            # Preserve the expression exactly through the downstream
                            # enclosing middleware when any reference is unknown.
                            field.enclosing = "no-enclosing"
                        else:
                            # A resolved expression is plain content. Braces prevent the
                            # next middleware from interpreting it as another reference.
                            field.value = "{" + joined + "}"
                            resolved_fields.append(field.key)
                        continue

                if _value_is_nonstring_or_enclosed(field.value):
                    continue
                try:
                    referenced_value = string_values[field.value.lower()]
                except KeyError:
                    continue

                nested_concatenation = _split_concatenation(referenced_value)
                if nested_concatenation is None:
                    field.value = referenced_value
                else:
                    resolved_reference = resolve_reference_content(field.value)
                    if resolved_reference is None:
                        continue
                    field.value = "{" + resolved_reference + "}"
                resolved_fields.append(field.key)

            if resolved_fields:
                entry.parser_metadata[self.metadata_key()] = resolved_fields

        return library


# TODO Middleware to replace field values with string references, if found

# TODO Middleware to resolve Crossref
