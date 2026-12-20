from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

EN_TO_JP_ALIASES: dict[str, str] = {
    # Retro handhelds
    "gameboy advance sp": "ゲームボーイアドバンスSP",
    "game boy advance sp": "ゲームボーイアドバンスSP",
    "gameboy advance": "ゲームボーイアドバンス",
    "game boy advance": "ゲームボーイアドバンス",
    "gameboy pocket": "ゲームボーイポケット",
    "game boy pocket": "ゲームボーイポケット",
    "gameboy color": "ゲームボーイカラー",
    "game boy color": "ゲームボーイカラー",
    "gameboy micro": "ゲームボーイミクロ",
    "game boy micro": "ゲームボーイミクロ",
    "gameboy": "ゲームボーイ",
    "game boy": "ゲームボーイ",
    "nintendo 3ds": "ニンテンドー3DS",
    "new 3ds": "Newニンテンドー3DS",
    "3ds": "ニンテンドー3DS",
    "nintendo ds": "ニンテンドーDS",
    "wonderswan color": "ワンダースワンカラー",
    "wonderswan": "ワンダースワン",
    "neo geo pocket": "ネオジオポケット",
    "game gear": "ゲームギア",
    "ps vita": "PS Vita",
    "playstation vita": "PS Vita",
    "psp": "PSP",
    # Retro consoles
    "super famicom": "スーパーファミコン",
    "famicom": "ファミコン",
    "pc engine": "PCエンジン",
    "sega saturn": "セガサターン",
    "dreamcast": "ドリームキャスト",
    "mega drive": "メガドライブ",
    "nintendo 64": "ニンテンドー64",
    "gamecube": "ゲームキューブ",
    "game cube": "ゲームキューブ",
    "playstation 2": "プレステ2",
    "playstation": "プレイステーション",
    # Cameras & lenses
    "olympus pen": "オリンパス ペン",
    "olympus mju": "オリンパス ミュー",
    "olympus": "オリンパス",
    "pentax": "ペンタックス",
    "minolta": "ミノルタ",
    "konica": "コニカ",
    "yashica": "ヤシカ",
    "contax": "コンタックス",
    "ricoh": "リコー",
    "fujifilm": "富士フイルム",
    "nikon": "ニコン",
    "canon": "キヤノン",
    "leica": "ライカ",
    "mamiya": "マミヤ",
    "bronica": "ブロニカ",
    "cyber-shot": "サイバーショット",
    "cybershot": "サイバーショット",
    "coolpix": "クールピクス",
    "film camera": "フィルムカメラ",
    "digital camera": "デジカメ",
    "digicam": "デジカメ",
    "compact camera": "コンパクトカメラ",
    "lens": "レンズ",
    # Electronics & audio
    "sony walkman": "ソニー ウォークマン",
    "walkman": "ウォークマン",
    "md player": "MDプレーヤー",
    "minidisc": "MDプレーヤー",
    "discman": "ディスクマン",
    "cassette player": "カセットプレーヤー",
    "camcorder": "ビデオカメラ",
    "handycam": "ハンディカム",
    "synthesizer": "シンセサイザー",
    "turntable": "ターンテーブル",
    # Common modifiers
    "junk": "ジャンク",
    "untested": "動作未確認",
    "bundle": "まとめ売り",
    "console": "本体",
}

PRESETS: dict[str, dict[str, object]] = {
    "junk-cameras": {
        "description": "Untested & junk vintage film/digital compact cameras (Olympus, Pentax, Minolta, Konica, Canon IXY, Cyber-shot)",
        "junk_mode": True,
        "queries": (
            "オリンパス フィルムカメラ",
            "ペンタックス コンパクトカメラ",
            "ミノルタ フィルムカメラ",
            "コニカ フィルムカメラ",
            "キヤノン IXY デジカメ",
            "ソニー サイバーショット",
        ),
    },
    "retro-handhelds": {
        "description": "Game Boy series, WonderSwan, PSP, and Nintendo 3DS handheld deals",
        "junk_mode": True,
        "queries": (
            "ゲームボーイポケット 本体",
            "ゲームボーイカラー 本体",
            "ゲームボーイアドバンスSP 本体",
            "ワンダースワン 本体",
            "ニンテンドー3DS 本体",
            "PSP 本体",
        ),
    },
    "retro-consoles": {
        "description": "Japanese retro home consoles (Super Famicom, PC Engine, Saturn, Dreamcast, GameCube)",
        "junk_mode": False,
        "queries": (
            "スーパーファミコン 本体",
            "PCエンジン 本体",
            "セガサターン 本体",
            "ドリームキャスト 本体",
            "ゲームキューブ 本体",
        ),
    },
    "walkman-audio": {
        "description": "Vintage portable audio (Sony Walkman, MiniDisc players, Discman)",
        "junk_mode": True,
        "queries": (
            "ソニー ウォークマン カセット",
            "MDプレーヤー",
            "ソニー ディスクマン",
        ),
    },
}

_SORTED_ALIASES: tuple[tuple[str, str], ...] = tuple(
    sorted(EN_TO_JP_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True)
)
_ALIAS_PATTERN = re.compile(
    rf"(?<![A-Za-z0-9])(?:{'|'.join(re.escape(k) for k, _ in _SORTED_ALIASES)})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_HAS_JAPANESE_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")
_HAS_ASCII_WORD_RE = re.compile(r"[A-Za-z]{2,}")


@dataclass(frozen=True)
class ResolvedQuery:
    original: str
    jp_query: str
    active_query: str
    sold_query: str
    matched_aliases: tuple[tuple[str, str], ...]
    used_translator: bool
    warning: str | None


def _default_en_to_jp_translator(text: str) -> str:
    from deep_translator import GoogleTranslator

    result = GoogleTranslator(source="auto", target="ja").translate(text)
    return result if isinstance(result, str) else ""


def _default_jp_to_en_translator(text: str) -> str:
    from deep_translator import GoogleTranslator

    result = GoogleTranslator(source="ja", target="en").translate(text)
    return result if isinstance(result, str) else ""


def _normalize_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _uppercase_model_tokens(text: str) -> str:
    """Normalize leftover ASCII alphanumeric model tokens like xa2 -> XA2."""

    def _repl(match: re.Match[str]) -> str:
        token = match.group(0)
        if any(ch.isdigit() for ch in token) and token.islower():
            return token.upper()
        return token

    return re.sub(r"\b[a-zA-Z0-9-]+\b", _repl, text)


def resolve_query(
    query: str,
    *,
    junk_mode: bool = False,
    translate: bool = False,
    translator: Callable[[str], str] | None = None,
) -> ResolvedQuery:
    """Resolve user query into Japanese Mercari queries for active and sold searches."""
    cleaned = _normalize_spaces(query)
    matched: list[tuple[str, str]] = []

    def _replace_alias(match: re.Match[str]) -> str:
        matched_key = match.group(0).lower()
        jp_term = EN_TO_JP_ALIASES[matched_key]
        matched.append((matched_key, jp_term))
        return jp_term

    working = _ALIAS_PATTERN.sub(_replace_alias, cleaned)

    working = _normalize_spaces(_uppercase_model_tokens(working))
    used_translator = False
    warning: str | None = None

    if translate and not matched and not _HAS_JAPANESE_RE.search(working) and _HAS_ASCII_WORD_RE.search(working):
        fn = translator or _default_en_to_jp_translator
        try:
            translated = _normalize_spaces(fn(working))
            if translated:
                working = translated
                used_translator = True
        except Exception as exc:  # noqa: BLE001
            warning = f"Translation unavailable ({exc}); using raw query."

    if junk_mode:
        sold_base = _normalize_spaces(working.replace("ジャンク", ""))
        sold_query = sold_base or working
        active_query = working if "ジャンク" in working else _normalize_spaces(f"{working} ジャンク")
    else:
        active_query = working
        sold_query = working

    return ResolvedQuery(
        original=cleaned,
        jp_query=working,
        active_query=active_query,
        sold_query=sold_query,
        matched_aliases=tuple(matched),
        used_translator=used_translator,
        warning=warning,
    )


def translate_text(
    text: str,
    translator: Callable[[str], str] | None = None,
) -> tuple[str, str | None]:
    """Translate Japanese text to English with graceful fallback on error."""
    if not text or not text.strip():
        return text, None
    fn = translator or _default_jp_to_en_translator
    try:
        translated = fn(text)
        return (translated or text), None
    except Exception as exc:  # noqa: BLE001
        return text, f"Translation unavailable ({exc}); showing original Japanese text."
