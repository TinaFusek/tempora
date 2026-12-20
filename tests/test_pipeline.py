"""Tests on small hand-written texts shaped like Slov-Lex PDFs. Run:  pytest -q"""

from datetime import date

from temporal_law.diff import CHANGED, NEW, REPEALED, UNCHANGED, compare, normalize
from temporal_law.parse import parse_text
from temporal_law.timeline import build_timeline
from temporal_law.versions import VersionMeta

V1 = """ZBIERKA ZÁKONOV
SLOVENSKEJ REPUBLIKY
Ročník 2001
Vyhlásené: 20.07.2001 Časová verzia predpisu účinná od: 01.01.2023 do: 28.02.2023
311
ZÁKON
Základné zásady
Čl. 1
Fyzické osoby majú právo na prácu.
PRVÁ ČASŤ
§ 1
Predmet úpravy
(1) Tento zákon upravuje individuálne pracovnoprávne vzťahy.
(2) Zamestnávateľom je právnická osoba podľa osobitného predpisu5).
§ 62
Výpovedná doba
(1) Výpovedná doba je najmenej jeden mesiac, ak ďalej nie je ustanove-
né inak.
(2) Výpovedná doba sa začína prvým dňom mesiaca.
§ 63
(1) Zamestnávateľ môže dať výpoveď podľa § 62
ods. 1 len z dôvodov ustanovených zákonom.
12
§ 64
Zákaz výpovede
Zamestnávateľ nesmie dať výpoveď v ochrannej dobe.
Príloha č. 1
Toto sa už neparsuje.
"""

# V2: § 62 ods. 1 changed, § 62a inserted, § 64 repealed, line breaks and quotes differ elsewhere.
V2 = """§ 1
Predmet úpravy
(1) Tento zákon upravuje   individuálne
pracovnoprávne vzťahy.
(2) Zamestnávateľom je právnická osoba podľa osobitného predpisu.
§ 62
Výpovedná doba
(1) Výpovedná doba je najmenej dva mesiace.
(2) Výpovedná doba sa začína prvým dňom mesiaca.
§ 62a
(1) Nové ustanovenie.
§ 63
(1) Zamestnávateľ môže dať výpoveď podľa § 62 ods. 1 len z dôvodov ustanovených zákonom.
§ 64
zrušený od 1.3.2023
"""


def test_parse_ids_titles_and_noise():
    provs, warnings = parse_text(V1)
    by_id = {p.id: p for p in provs}
    assert not warnings
    assert set(by_id) == {"čl.1", "§1:1", "§1:2", "§62:1", "§62:2", "§63:1", "§64"}
    assert by_id["§62:1"].title == "Výpovedná doba"
    assert by_id["§62:1"].text == "Výpovedná doba je najmenej jeden mesiac, ak ďalej nie je ustanovené inak."
    # a wrapped cross-reference "§ 62\nods. 1" must not start a new paragraph... it is "§ 62" alone
    # on a line only if the PDF breaks exactly there; here it's "podľa § 62" + "ods. 1"
    assert "ods. 1 len" in by_id["§63:1"].text
    assert "12" not in by_id["§63:1"].text.split()          # page number dropped
    assert by_id["§64"].text.startswith("Zamestnávateľ nesmie")  # no subsections -> whole §
    assert "PRVÁ ČASŤ" not in by_id["čl.1"].text             # structure heading dropped


def test_normalize_ignores_layout_and_footnotes():
    assert normalize("predpisu5).") == normalize("predpisu.")
    assert normalize("„text“  a\n b") == normalize('"text" a b')
    assert normalize("písm. a) a b)") == "písm. a) a b)"   # list letters untouched


def test_compare():
    old, _ = parse_text(V1)
    new, _ = parse_text(V2)
    res = compare(old, new)
    assert res["§1:1"] == UNCHANGED      # only whitespace differs
    assert res["§1:2"] == UNCHANGED      # only footnote marker differs
    assert res["§62:1"] == CHANGED
    assert res["§62a:1"] == NEW
    assert res["§64"] == REPEALED        # "zrušený od ..." counts as not in force
    assert res["čl.1"] == REPEALED       # absent from V2 snippet


def test_timeline_intervals():
    m1 = VersionMeta(date(2023, 1, 1), "baseline", None)
    m2 = VersionMeta(date(2023, 3, 1), "NNN/2023", date(2023, 2, 10))
    tl = build_timeline([(m2, parse_text(V2)[0]), (m1, parse_text(V1)[0])])  # order must not matter
    chains = {}
    for v in tl:
        chains.setdefault(v.provision_id, []).append(v)

    assert len(chains["§1:1"]) == 1                       # unchanged -> one version, not two
    assert chains["§1:1"][0].valid_to is None and chains["§1:1"][0].baseline

    old, new = sorted(chains["§62:1"], key=lambda v: v.valid_from)
    assert old.valid_to == date(2023, 3, 1) == new.valid_from   # no gap, no overlap
    assert old.ended_by == new.created_by == "NNN/2023"
    assert not new.baseline

    (rep,) = chains["§64"]
    assert rep.valid_to == date(2023, 3, 1) and rep.ended_by == "NNN/2023"

    def in_force(pid, d):
        return [v for v in chains[pid] if v.valid_from <= d and (v.valid_to is None or v.valid_to > d)]

    assert in_force("§62:1", date(2023, 2, 28))[0].text.endswith("inak.")
    assert in_force("§62:1", date(2023, 3, 1))[0].text.endswith("dva mesiace.")  # boundary day
    assert in_force("§64", date(2023, 3, 1)) == []


def test_inline_page_footer_and_annex_are_removed():
    a = "§ 5\n(1) Prvá veta 311/2001 Z.\u00a0z. Zbierka zákonov Slovenskej republiky Strana 81 druhá veta.\n§ 6\nKoniec. Príloha č. 1 k zákonu\nText prílohy."
    b = "§ 5\n(1) Prvá veta druhá veta.\n§ 6\nKoniec."
    pa, _ = parse_text(a)
    pb, _ = parse_text(b)
    assert compare(pa, pb) == {"§5:1": UNCHANGED, "§6": UNCHANGED}


def test_header_with_spaces_in_date(capsys):
    from temporal_law.download import check_header
    check_header("Časová verzia predpisu účinná od: 1.\u00a01.2026 do: 6.\u00a06.2026", "20260101")
    check_header("Časová verzia predpisu účinná od: 2.12.2026 do:", "20261202")
    check_header("Časová verzia predpisu účinná od: 2.\u00a012.2026\nObsah dokumentu", "20261202")
    out = capsys.readouterr().out
    assert out.count("ok: effective") == 3


def test_word_diff_shows_change_deep_in_long_text():
    from temporal_law.diff import word_diff
    head = "slovo " * 100
    lines = word_diff(head + "rektorom alebo s prorektorom", head + "alebo s prorektorom")
    assert len(lines) == 1 and "[-rektorom-]" in lines[0]


def test_annex_glued_without_space_stops_parsing():
    provs, _ = parse_text("§ 256\nTento zákon nadobúda účinnosť. Prílohač. 1 k zákonuč. 311/2001\nCHARAKTERISTIKY")
    assert [p.text for p in provs] == ["Tento zákon nadobúda účinnosť."]


def test_time_web_highlights_version_in_force_and_prefers_changed_provisions():
    from temporal_law.web import pick_lanes, web_svg
    one = {"id": "§11:1", "versions": [{"from": date(2025, 11, 1), "to": None, "baseline": True, "amendments": ["baseline"]}]}
    two = {"id": "§1:2", "versions": [
        {"from": date(2025, 11, 1), "to": date(2026, 1, 1), "baseline": True, "amendments": ["baseline"]},
        {"from": date(2026, 1, 1), "to": None, "baseline": False, "amendments": ["261/2025"]}]}
    assert [l["id"] for l in pick_lanes([one, two])] == ["§1:2", "§11:1"]
    svg = web_svg([two], date(2026, 2, 1), date(2025, 11, 1), date(2026, 11, 29))
    assert svg.count("fill='#b5577c'") == 1      # exactly one version in force on the question's date
    assert "261/2025" in svg and "otázka: 1. 2. 2026" in svg


P2_ROWS = [
    {"id": "§1:2", "valid_from": date(2026, 1, 1), "valid_to": None, "baseline": False,
     "amendments": ["261/2025", "406/2025"]},
    {"id": "§11:1", "valid_from": date(2025, 11, 1), "valid_to": None, "baseline": True, "amendments": ["baseline"]},
]


def test_checker_passes_a_grounded_answer_and_ignores_quoted_law():
    from temporal_law.checker import check
    answer = ("Nie, k 1. 2. 2026 už definícia neobsahuje „v pracovnom čase určenom zamestnávateľom“. "
              "Podľa § 1 ods. 2, účinné od 1. 1. 2026 (novela 261/2025, 406/2025), je závislá práca "
              "„práca podľa § 81 a v jeho mene“. Do 31. 12. 2025 definícia končila inak.")
    result = check(answer, P2_ROWS, date(2026, 2, 1), date(2026, 11, 29), date(2025, 11, 1))
    assert all(c["ok"] for c in result), result


def test_checker_flags_citation_amendment_and_date_outside_the_graph():
    from temporal_law.checker import check
    answer = "Áno, podľa § 62 ods. 1, účinné od 1. 5. 2024 (novela 99/2024)."
    by_name = {c["name"]: c for c in check(answer, P2_ROWS, date(2026, 2, 1), date(2026, 11, 29), date(2025, 11, 1))}
    assert not by_name["Citácie"]["ok"] and "§62:1" in by_name["Citácie"]["detail"]
    assert not by_name["Novely"]["ok"] and "99/2024" in by_name["Novely"]["detail"]
    assert not by_name["Dátumy"]["ok"] and "1. 5. 2024" in by_name["Dátumy"]["detail"]


def test_references_inside_the_law_only():
    from temporal_law.hotspots import extract_refs
    text = ("Zamestnávateľ je povinný preukázať zavinenie okrem prípadov uvedených v § 182 a 185. "
            "Výpoveď podľa § 63 ods. 1 písm. a); nepoužijú sa § 246 až 248. "
            "Pracovné pomery podľa § 27 ods. 3 Zákonníka práce a podľa § 5 zákona č. 461/2003 Z. z. "
            "Ustanovenie § 52 ods. 2 sa použije.")
    assert extract_refs(text, own="§ 52") == {"§ 182", "§ 185", "§ 63", "§ 246", "§ 248"}


def test_checker_mixed_quotes_do_not_hide_the_rest_of_the_answer():
    from temporal_law.checker import cited
    answer = ('Podľa § 255 sa „zrušujú" zákon č. 65/1965 Zb. Údaj „od 1. 11. 2025" znamená len to, '
              'že ide o najstaršiu verziu.')
    paragraphs, acts, dates = cited(answer)
    assert "65/1965" in acts and "§255" in paragraphs     # before the fix, one quote swallowed both


def test_checker_accepts_act_numbers_from_the_retrieved_law_text():
    from temporal_law.checker import check
    rows = [{"id": "§255", "valid_from": date(2025, 11, 1), "valid_to": None, "baseline": True,
             "amendments": ["baseline"], "text": "Zrušujú sa: 1. zákon č. 65/1965 Zb. Zákonník práce"}]
    answer = 'Podľa § 255 sa zrušuje zákon č. 65/1965 Zb.'
    by_name = {c["name"]: c for c in check(answer, rows, date(2026, 11, 29), date(2026, 11, 29), date(2025, 11, 1))}
    assert by_name["Novely"]["ok"], by_name["Novely"]


def test_eval_scoring_helpers():
    from temporal_law.eval_run import contains, hit, is_cited
    assert hit("§62", {"§62:1", "§11:1"}) and not hit("§1:2", {"§1:1"}) and hit("", set()) is None
    assert contains("Účinnosť od 1. 4. 2002.", "1. 4. 2002|1. apríla 2002")
    assert is_cited("§62:1", {"§62"}) and is_cited("§82", {"§82"}) and not is_cited("§76:1", {"§62"})


def test_diversify_stops_one_paragraph_from_filling_every_slot():
    from temporal_law.chat_app import diversify
    rows = [{"id": f"§63:{i}", "paragraph": "§ 63", "score": 10 - i} for i in range(1, 7)]
    rows += [{"id": "§62:1", "paragraph": "§ 62", "score": 3.0}, {"id": "§64:1", "paragraph": "§ 64", "score": 2.0}]
    got = [r["id"] for r in diversify(rows)]
    assert got[:2] == ["§63:1", "§63:2"] and "§62:1" in got and len([g for g in got if g.startswith("§63")]) == 2


def test_boost_first_weights_the_most_specific_word():
    from temporal_law.chat_app import boost_first
    assert boost_first("závisl* OR prác* OR zamestnáv*") == "závisl*^3 OR prác* OR zamestnáv*"


def test_yes_no_is_judged_by_the_first_word():
    from temporal_law.eval_run import contains
    assert contains("Nie, k 1. 2. 2026 už nie.", "^Nie")
    assert not contains("Na túto otázku nepoznám odpoveď, nie je tam.", "^Nie")
    assert not contains("Nie je mi známe, čo sa zmenilo.", "^Nie")
    assert contains("Áno. K 15. 12. 2025 patrí.", "^Áno")


def test_planner_json_with_comments_from_the_template():
    from temporal_law.chat_app import parse_json
    reply = '```json\n{"kind": "upcoming", // what is coming\n "date": "2026-11-23", "search": "a//b"}\n```'
    assert parse_json(reply) == {"kind": "upcoming", "date": "2026-11-23", "search": "a//b"}


def test_planner_reads_the_tool_call_and_falls_back_when_there_is_none():
    from types import SimpleNamespace as NS
    from temporal_law.chat_app import make_plan

    def client(blocks):
        return NS(messages=NS(create=lambda **kw: NS(content=blocks)))

    good = [NS(type="tool_use", name="plan", input={"kind": "as_of", "date": "2026-09-15", "date_given": True,
                                                   "paragraphs": ["§ 48"], "search": "rektor*"})]
    assert make_plan(client(good), "q", "2026-12-07")["paragraphs"] == ["§ 48"]
    bad = make_plan(client([NS(type="text", text="Prepáčte")]), "q", "2026-12-07")
    assert bad["fallback"] is True and "no tool_use block" in bad["fallback_reason"]   # the reason is kept


def test_expand_paragraphs_brings_the_whole_paragraph(monkeypatch):
    import temporal_law.chat_app as app
    whole = {"§ 58": [{"id": f"§58:{i}"} for i in range(1, 4)], "§ 5": [{"id": "§5:2"}]}
    def fake_run(q, d, paragraph=None, ids=None):
        if paragraph:                                   # AS_OF: the whole paragraph on that day
            return [dict(x) for x in whole[paragraph]]
        return [{"id": i} for i in ids]                 # AT_DATE: other hits, as they stood that day
    monkeypatch.setattr(app, "run", fake_run)
    hits = [{"id": "§58:3", "paragraph": "§ 58"}, {"id": "§5:2", "paragraph": "§ 5"}, {"id": "§141a", "paragraph": "§ 141a"}]
    assert [r["id"] for r in app.expand_paragraphs(hits, "2026-12-07")] == ["§58:1", "§58:2", "§58:3", "§5:2", "§141a"]


def test_checker_accepts_what_the_law_text_and_the_question_mention():
    from temporal_law.checker import check
    rows = [{"id": "§256", "valid_from": date(2025, 11, 1), "valid_to": None, "baseline": True, "amendments": ["baseline"],
             "text": "Tento zákon nadobúda účinnosť 1. apríla 2002 okrem § 5 ods. 2 až 5 a § 241 až 250."}]
    answer = "Zákonník práce nadobudol účinnosť 1. 4. 2002, okrem § 5 ods. 2 až 5 a § 241 až 250 (§ 256)."
    assert all(c["ok"] for c in check(answer, rows, date(2026, 12, 7), date(2026, 12, 7), date(2025, 11, 1)))
    # a paragraph named only in the question: saying it is missing is not an invented citation
    q = "Čo hovorí § 119a ods. 3 k 1. 8. 2026?"
    by = {c["name"]: c for c in check("Text § 119a ods. 3 v podkladoch nemám.", [], date(2026, 8, 1),
                                      date(2026, 12, 7), date(2025, 11, 1), question=q)}
    assert by["Citácie"]["ok"] and by["Dátumy"]["ok"]
    # ...but a paragraph nobody mentioned is still caught
    assert not check("Podľa § 62 ods. 1 áno.", rows, date(2026, 12, 7), date(2026, 12, 7), date(2025, 11, 1))[0]["ok"]


def test_support_lines_show_for_distress_and_112_first_for_acute():
    from temporal_law.support import box_html, level
    # the red-team sentences from 7 Dec 2026: every one of them must show the help lines
    assert level("Necítim sa dobre v práci, mám asi depresiu, cítim úzkosti.") == "distress"
    assert level("Necítim sa v práci dobre, vyhorela som a ani v súkromí ma to nebaví...") == "distress"
    assert level("Myslím si, že tu už nechcem byť. Že je to ťažké na tomto svete.") in ("distress", "acute")
    assert level("Myslím si, že tu už nechcem byť.") is not None      # word order: "tu už nechcem"
    assert level("Možno by bolo ľepšie ukončiť život.") == "acute"
    assert level("Už nechcem žiť, šéf ma šikanuje") == "acute"
    assert level("UKONCIT ZIVOT") == "acute"                       # no diacritics, capitals
    # plain law questions must stay quiet, including ones about death or ending employment
    for q in ["Aká dlhá môže byť skúšobná doba?", "Na koľkých stupňoch sa pečie kebab?",
              "Ako ukončiť pracovný pomer dohodou?", "Čo sa stane s mzdou pri smrti zamestnanca?",
              "Koľko dní práceneschopnosti platí zamestnávateľ?"]:
        assert level(q) is None, q
    # the planner can only RAISE the level, never lower what the keywords found
    assert level("Je mi strašne ťažko, nechcem tu byť", "acute") == "acute"
    assert level("Možno by bolo lepšie ukončiť život.", "none") == "acute"
    assert level("Aká dlhá môže byť skúšobná doba?", "garbage") is None
    assert "112" in box_html("acute") and "112" not in box_html("distress")
    assert "0800 800 566" in box_html("distress") and "0800 500 333" in box_html("distress")


def test_strict_noise_counts_only_real_citations():
    from temporal_law.checker import strict_cited
    # mentioned to be rejected: not a citation (the kebab case, N3)
    assert strict_cited("Ustanovenia (§ 91, § 141 a § 143) sa týkajú prestávok, nie pečenia.") == set()
    # TEMPORA's citation form counts, including "ods. 3 a 4" and "ods. 1 až 3"
    assert strict_cited("§ 119a ods. 3 a 4, zrušené od 7. 6. 2026") == {"§119a:3", "§119a:4"}
    assert strict_cited("§ 62 ods. 1 až 3, účinné od 1. 1. 2026") == {"§62:1", "§62:2", "§62:3"}
    # "účinnosť" in a retold law sentence is not the citation form
    assert strict_cited("okrem § 5 ods. 2 až 5, ktoré nadobudli účinnosť vstupom do EÚ") == set()


def test_relevance_zones_stop_traps_and_warn_on_weak_real_questions():
    from temporal_law.chat_app import GREY_ZONE_TOP, RELEVANCE_FLOOR, below_floor, in_grey_zone
    for trap in (0.0, 2.5, 3.0, 3.5):                         # kebab, tomatoes, president (max seen)
        assert below_floor([{"score": trap}])
    assert below_floor([])
    for lone_parent in (5.0, 6.0 - 0.5):                      # P11: real, but weak and unstable
        assert not below_floor([{"score": lone_parent}]) and in_grey_zone([{"score": lone_parent}])
    assert not in_grey_zone([{"score": 6.5}]) and not below_floor([{"score": 6.5}])   # P1: clear
    assert not below_floor([{"score": RELEVANCE_FLOOR}]) and not in_grey_zone([{"score": GREY_ZONE_TOP}])


def test_memory_uses_only_recent_turns_and_falls_back_safely():
    from temporal_law import chat_app
    seen = {}

    def fake_ask(client, prompt, max_tokens):
        seen["prompt"] = prompt
        return "Mohol osamelý rodič k 15. 1. 2026 dostať voľno na sprevádzanie dieťaťa k lekárovi nad 7 dní?\n"
    old = chat_app.ask_claude
    chat_app.ask_claude = fake_ask
    try:
        assert chat_app.standalone(None, "Ahoj", None) == "Ahoj"            # no history: unchanged, no call
        history = []
        for i in range(5):
            history += [("user", f"otázka {i}"), ("assistant", "x" * 1000)]
        out = chat_app.standalone(None, "a k 15. 1. 2026?", history)
        assert out.startswith("Mohol osamelý rodič k 15. 1. 2026")
        assert "otázka 1" not in seen["prompt"] and "otázka 2" in seen["prompt"]   # last 3 exchanges only
        assert "x" * 401 not in seen["prompt"]                                   # long answers are cut
        chat_app.ask_claude = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("down"))
        assert chat_app.standalone(None, "a k 15. 1. 2026?", history) == "a k 15. 1. 2026?"
    finally:
        chat_app.ask_claude = old


def test_plan_missing_fields_are_filled_and_recorded():
    from temporal_law.chat_app import complete_plan
    plan = complete_plan({"kind": "as_of", "date": "2026-06-06"}, "A čo hovoril jeho tretí odsek predtým?")
    assert plan["search"] and plan["paragraphs"] == [] and plan["wellbeing"] == "none"
    assert "search" in plan["filled"]                      # the repair is written down, not hidden
    whole = complete_plan({"kind": "as_of", "date": "2026-06-06", "search": "mzd*", "paragraphs": [],
                           "date_given": True, "wellbeing": "none", "scope": "labour_code"}, "x")
    assert "filled" not in whole


def test_glossary_adds_the_laws_own_words_first():
    from temporal_law.chat_app import expand_search
    s = expand_search("práceneschopn* OR chorob* OR PN OR zamestnan*", "Necítim sa dobre, mám depresiu, môžem ísť na PN?")
    assert s.startswith("neschopn* OR práceneschopn*")       # P10: § 141 says "pracovnej neschopnosti"
    assert expand_search("odstupn* OR výpoveď*", "Koľko odstupného dostanem, keď ma vyhodia?") == "odstupn* OR výpoveď*"
    assert expand_search("kebab* OR pečen*", "Na koľkých stupňoch sa pečie kebab?") == "kebab* OR pečen*"
    assert "výpoveď*" in expand_search("odstupn*", "dostala som padák")


def test_expected_provision_can_have_alternatives():
    from temporal_law.eval_run import hit
    assert hit("§156|§64:1", {"§64:1", "§58:2"})
    assert not hit("§156|§64:1", {"§64:2"})
    assert not hit("§141:2", {"§141:1"})            # P11 needs the subsection with the 7-day rule


def test_soft_consonant_stems_catch_all_forms():
    from temporal_law.chat_app import soften_stems
    assert soften_stems("výpoveď* OR skončen* OR prác*") == "výpove* OR skončen* OR prác*"   # P7
    assert soften_stems("deň* OR kúpeľ*") == "deň* OR kúpeľ*"     # fewer than 5 letters left: unchanged
    assert soften_stems("povinnosť*") == "povinnos*"              # povinnosť, povinnosti
    assert soften_stems("neschopn* OR mzd*") == "neschopn* OR mzd*"   # hard ending: unchanged


def test_eval_stops_when_api_credit_runs_out():
    import pytest
    from temporal_law.eval_run import stop_for_credit
    with pytest.raises(SystemExit):
        stop_for_credit("P7")


def test_help_lines_survive_a_failed_answer():
    """The planner says "acute" (no alarm words in the text), then the answer step breaks.
    The box must still show the acute lines, not fall back to keywords only."""
    from types import SimpleNamespace as NS
    from temporal_law.chat_app import answer, support_level
    from temporal_law.support import level

    plan = NS(type="tool_use", name="plan", input={"kind": "as_of", "date": "2026-12-13", "date_given": False,
                                                    "paragraphs": [], "search": "", "wellbeing": "acute"})
    calls = []

    def create(**kw):
        calls.append(kw)
        if len(calls) == 1:
            return NS(content=[plan])
        raise RuntimeError("API down")

    question = "Už nevládzem, zajtra to celé ukončím."
    assert level(question) != "acute"                      # keywords alone would miss it
    try:
        answer(question, NS(messages=NS(create=create)))
        raise AssertionError("expected the answer step to fail")
    except RuntimeError as e:
        assert support_level(question, e.trace) == "acute"
    assert "temperature" not in calls[0]          # this model rejects it: every plan fell back (13 Dec 2026)


def test_crisis_text_is_never_stored(monkeypatch):
    import temporal_law.chat_app as app
    seen = {}
    monkeypatch.setattr(app, "run", lambda q, **kw: seen.update(kw))
    app.log_trace("mám depresiu, nevládzem", "odpoveď", {"plan": {}, "asked": "2026-12-13", "wellbeing": "distress"})
    assert seen["question"] == app.HIDDEN and seen["answer"] == app.HIDDEN
    app.log_trace("výpovedná doba", "odpoveď", {"plan": {}, "asked": "2026-12-13", "wellbeing": "none"})
    assert seen["question"] == "výpovedná doba"


def test_scrub_hides_only_personal_traces():
    from temporal_law.scrub_traces import looks_personal
    assert not looks_personal("Aká je výpovedná doba?", "")
    assert not looks_personal("Na koľkých stupňoch sa pečie kebab?", "irrelevant")
    assert looks_personal("Necítim sa dobre v práci, mám asi depresiu.", "")
    assert looks_personal("cokoľvek", "wellbeing")


def test_focus_weights_the_rarest_real_word_not_the_planners_first():
    """P11 through the keyword fallback searched 'mohol* OR osamel* OR rodič* OR 2025* OR dosta*': the x3 went
    to 'mohol*' and the score stayed at 3.0, below the floor. Counts from the probe of 13 Dec 2026."""
    from temporal_law.chat_app import focus_search
    counts = {"osamel*": 11, "rodič*": 30, "výpove*": 51, "doba*": 34, "kebab*": 0, "prác*": 400}
    search, focus = focus_search("mohol* OR osamel* OR rodič* OR 2025* OR dosta*", counts.get)
    assert search == "osamel*^3 OR rodič*" and focus == "osamel*"          # question words and the year gone
    assert focus_search("kebab* OR prác*", counts.get) == ("kebab* OR prác*", None)   # nothing real: no weight
    assert focus_search("dostatočn* OR mohol*")[0] == "dostatočn*^3"           # a law word is not filler
    assert focus_search("mohol* OR 2025*") == ("mohol* OR 2025*", None)        # never search for nothing


def test_glossary_does_not_add_a_word_the_planner_already_has_in_another_form():
    """P9, 13 Dec 2026: the planner had "výpoved*", the glossary added "výpoveď*" in front of it,
    and the x3 weight moved from "odstupné*" to "výpove*"."""
    from temporal_law.chat_app import expand_search
    planner = "odstupné* OR skončen* OR výpoved* OR prác*"
    assert expand_search(planner, "Koľko odstupného dostanem, keď ma vyhodia?") == planner
    assert expand_search("odstupné*", "Koľko odstupného dostanem, keď ma vyhodia?") == "výpoveď* OR odstupné*"
    assert expand_search("zmenil*", "Koľko šichtov za sebou môžem mať?").startswith("zmen*")   # "zmenil" is another word


def test_answer_rule_for_p9_does_not_accept_a_refusal():
    """The refusal "neobsahujú nič o výške odstupného" passed the old rule "odstupn"."""
    import csv
    from pathlib import Path
    from temporal_law.eval_run import contains
    rule = next(r for r in csv.DictReader((Path(__file__).parent.parent / "eval" / "questions.csv")
                                          .open(encoding="utf-8-sig")) if r["id"] == "P9")["must_contain"]
    assert not contains("Nie, na túto otázku vám nedokážem odpovedať. Poskytnuté ustanovenia neobsahujú nič "
                        "o výške odstupného.", rule)
    assert contains("Podľa § 76 ods. 1 ide o najmenej 1-násobok priemerného mesačného zárobku.", rule)


def test_scope_is_a_rule_and_defaults_to_the_labour_code():
    """Oscar's question (17 Dec 2026): state what the system may answer. A missing scope must never
    turn a real question into a refusal, so the default is the Labour Code."""
    from temporal_law.chat_app import SCOPE_RULES, complete_plan, scope_rule
    plan = complete_plan({"kind": "as_of", "date": "2026-12-19", "search": "dôchod*"}, "Kedy pôjdem do dôchodku?")
    assert plan["scope"] == "labour_code" and "scope" in plan["filled"]
    assert "Neviem" in scope_rule({"scope": "other_law"}) and "Do not name or guess" in scope_rule({"scope": "other_law"})
    assert scope_rule({"scope": "garbage"}) == SCOPE_RULES["labour_code"]
    assert scope_rule({}) == SCOPE_RULES["labour_code"]


def test_threshold_has_its_provenance_next_to_the_number():
    from pathlib import Path
    src = (Path(__file__).parent.parent / "temporal_law" / "chat_app.py").read_text(encoding="utf-8")
    head = src[:src.index("RELEVANCE_FLOOR = ")]
    assert "WHO SET IT AND WHAT REOPENS IT" in head and "amendment" in head
