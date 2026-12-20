from jp_deal_finder.keywords import PRESETS, resolve_query, translate_text


def test_resolve_multiword_english_phrase_preserves_model_number():
    res = resolve_query("olympus xa2")
    assert res.jp_query == "オリンパス XA2"
    assert res.active_query == "オリンパス XA2"
    assert res.sold_query == "オリンパス XA2"
    assert ("olympus", "オリンパス") in res.matched_aliases


def test_resolve_longest_phrase_first():
    res = resolve_query("gameboy pocket")
    assert res.jp_query == "ゲームボーイポケット"
    assert res.matched_aliases == (("gameboy pocket", "ゲームボーイポケット"),)


def test_resolve_raw_japanese_passthrough():
    res = resolve_query("ゲームボーイカラー 本体")
    assert res.jp_query == "ゲームボーイカラー 本体"
    assert res.matched_aliases == ()


def test_resolve_junk_mode_appends_junk_only_to_active_query():
    res = resolve_query("gameboy advance sp", junk_mode=True)
    assert res.sold_query == "ゲームボーイアドバンスSP"
    assert res.active_query == "ゲームボーイアドバンスSP ジャンク"


def test_resolve_junk_mode_strips_junk_from_sold_query_when_user_included_it():
    res = resolve_query("オリンパス XA ジャンク", junk_mode=True)
    assert res.active_query == "オリンパス XA ジャンク"
    assert res.sold_query == "オリンパス XA"


def test_resolve_optional_translator_used_for_unmapped_english():
    def fake_translator(text: str) -> str:
        assert text == "vintage rangefinder"
        return "ヴィンテージ レンジファインダー"

    res = resolve_query("vintage rangefinder", translate=True, translator=fake_translator)
    assert res.jp_query == "ヴィンテージ レンジファインダー"
    assert res.used_translator is True
    assert res.warning is None


def test_resolve_translator_failure_falls_back_gracefully():
    def broken_translator(_text: str) -> str:
        raise RuntimeError("network offline")

    res = resolve_query("rare synth", translate=True, translator=broken_translator)
    assert res.jp_query == "rare synth"
    assert res.used_translator is False
    assert res.warning is not None and "offline" in res.warning


def test_translate_text_graceful_fallback():
    def broken(_text: str) -> str:
        raise ConnectionError("timeout")

    translated, warning = translate_text("動作未確認です", translator=broken)
    assert translated == "動作未確認です"
    assert warning is not None


def test_presets_have_expected_keys_and_nonempty_queries():
    assert {"junk-cameras", "retro-handhelds", "retro-consoles", "walkman-audio"} <= set(PRESETS)
    for name, preset in PRESETS.items():
        assert isinstance(preset["description"], str) and preset["description"]
        assert isinstance(preset["junk_mode"], bool)
        queries = preset["queries"]
        assert isinstance(queries, tuple) and len(queries) >= 3, name


def test_resolve_single_pass_no_double_substitution():
    res_3ds = resolve_query("nintendo 3ds")
    assert res_3ds.jp_query == "ニンテンドー3DS"
    assert res_3ds.matched_aliases == (("nintendo 3ds", "ニンテンドー3DS"),)

    res_new_3ds = resolve_query("new 3ds")
    assert res_new_3ds.jp_query == "Newニンテンドー3DS"
    assert res_new_3ds.matched_aliases == (("new 3ds", "Newニンテンドー3DS"),)

    res_vita = resolve_query("playstation vita")
    assert res_vita.jp_query == "PS Vita"
    assert res_vita.matched_aliases == (("playstation vita", "PS Vita"),)


def test_default_translators_handle_none_and_empty_without_stringifying_none(monkeypatch):
    import deep_translator

    class FakeGoogleTranslator:
        def __init__(self, source: str, target: str) -> None:
            self.source = source
            self.target = target

        def translate(self, _text: str):
            return None

    monkeypatch.setattr(deep_translator, "GoogleTranslator", FakeGoogleTranslator)

    res = resolve_query("rare synth", translate=True)
    assert res.jp_query == "rare synth"
    assert res.used_translator is False
    assert res.warning is None

    translated, warning = translate_text("動作未確認です")
    assert translated == "動作未確認です"
    assert warning is None

    class EmptyGoogleTranslator(FakeGoogleTranslator):
        def translate(self, _text: str):
            return ""

    monkeypatch.setattr(deep_translator, "GoogleTranslator", EmptyGoogleTranslator)
    res_empty = resolve_query("rare synth", translate=True)
    assert res_empty.jp_query == "rare synth"
    assert res_empty.used_translator is False

    translated_empty, warning_empty = translate_text("動作未確認です")
    assert translated_empty == "動作未確認です"
    assert warning_empty is None
