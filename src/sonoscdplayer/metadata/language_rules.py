"""Language packs that make titles comparable (e.g. "Teil 1" = "Part 1").

Packs are TOML files in language_rules_data/; they only list equivalent
words and bracketed qualifiers, never code or regular expressions.

Language codes are opt-in and independent from the OLED/UI locale. Packs may
declare equivalent whole words and bracketed qualifiers, never scripts/regexes.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import tomllib
import unicodedata

_RULE_DIR = Path(__file__).resolve().parent / 'language_rules_data'
_CODE = re.compile(r'[a-z]{2,3}(?:-[a-z0-9]{2,8})?')


def normalized_for_comparison(text: str | None) -> str:
    """NFKC, casefold and Latin accent tolerance; preserve non-Latin marks.

    No transliteration between scripts. Original text is left untouched.
    """
    if not text:
        return ''
    decomposed = unicodedata.normalize(
        'NFD', unicodedata.normalize('NFKC', text).casefold())
    chars = []
    latin_base = False
    for char in decomposed:
        unicode_category = unicodedata.category(char)
        if unicode_category.startswith('M'):
            if latin_base and unicode_category == 'Mn':
                continue
            chars.append(char)
            continue
        latin_base = unicodedata.name(char, '').startswith('LATIN ')
        chars.append(char if unicode_category.startswith(('L', 'N')) else ' ')
    return ' '.join(unicodedata.normalize('NFC', ''.join(chars)).split())


@dataclass(frozen=True)
class LanguageRules:
    """Equivalent words and soft/protected qualifiers of the enabled packs."""
    languages: tuple[str, ...] = ()
    word_aliases: tuple[tuple[str, ...], ...] = ()
    soft_suffixes: tuple[str, ...] = ()
    protected_suffixes: tuple[str, ...] = ()

    def normalize(self, text: str | None) -> str:
        """Comparison key for a title: case, accents, punctuation and aliases folded."""
        words = normalized_for_comparison(text).split()
        replacements = {alias: group[0]
                        for group in self.word_aliases for alias in group}
        return ' '.join(replacements.get(word, word) for word in words)


def _list(listed_values, field, *, max_items=100):
    if type(listed_values) is not list or len(listed_values) > max_items:
        raise ValueError(f'{field} must be a list of at most {max_items} strings')
    result = []
    for value in listed_values:
        if type(value) is not str or not 1 <= len(value) <= 80:
            raise ValueError(f'{field} contains invalid text')
        normalized_value = normalized_for_comparison(value)
        if not normalized_value:
            raise ValueError(f'{field} contains an empty value')
        result.append(normalized_value)
    if len(result) != len(set(result)):
        raise ValueError(f'{field} contains duplicates')
    return result


def load_language_rules(languages: tuple[str, ...], *,
                        rules_dir: Path | None = None) -> LanguageRules:
    """Read explicit language packs with strict validation; never use UI locale."""
    if (type(languages) is not tuple or len(languages) > 20
            or any(type(code) is not str or not _CODE.fullmatch(code)
                   for code in languages)
            or len(set(languages)) != len(languages)):
        raise ValueError('rule_languages must be unique language tags')
    base = _RULE_DIR if rules_dir is None else rules_dir
    aliases = []
    soft, protected = [], []
    for code in languages:
        try:
            with (base / (code + '.toml')).open('rb') as handle:
                rules_toml = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ValueError(f'cannot load matching rules for {code}') from exc
        if type(rules_toml) is not dict or set(rules_toml) - {
                'aliases', 'soft_suffixes', 'protected_suffixes'}:
            raise ValueError(f'invalid matching rules for {code}')
        soft.extend(_list(rules_toml.get('soft_suffixes', []), 'soft_suffixes'))
        protected.extend(_list(rules_toml.get('protected_suffixes', []),
                               'protected_suffixes'))
        groups = rules_toml.get('aliases', [])
        if type(groups) is not list or len(groups) > 100:
            raise ValueError('aliases must be a list of groups')
        for group in groups:
            terms = _list(group, 'alias group', max_items=10)
            if len(terms) < 2 or any(' ' in word for word in terms):
                raise ValueError('aliases require two or more single words')
            aliases.append(tuple(terms))
    all_tokens = [word for group in aliases for word in group]
    if len(set(all_tokens)) != len(all_tokens):
        raise ValueError('overlapping aliases in language packs')
    if (set(soft) & set(protected)
            or len(soft) != len(set(soft))
            or len(protected) != len(set(protected))):
        raise ValueError('duplicate or conflicting qualifiers in language packs')
    return LanguageRules(languages, tuple(aliases), tuple(soft), tuple(protected))
