from tender_extractor.sources.base import Context

from app.engine import RawRecord, make_settings
from app.extraction.translation_qa import check_translations


def ctx():
    raw = RawRecord(notice_text="", notice_url="", attachments=[], script_name="fr_marcheson_spn", crawled_at="")
    return Context(raw=raw, doc=None, profile={}, settings=make_settings())


def reasons(c):
    return {(f.field, f.reason) for f in c.flags}


def test_good_translation_passes():
    c = ctx()
    check_translations({"main_language": "FR", "local_title": "Travaux de réhabilitation de l'école 2026",
                        "notice_title": "Rehabilitation Works For The School 2026",
                        "local_description": "Réhabilitation de l'école maternelle pour un montant de 1 250 000 EUR.",
                        "notice_summary_english": "Rehabilitation of the nursery school for an amount of EUR 1,250,000."},
                       c, ai_ran=True)
    assert not reasons(c)


def test_numbers_language_and_completeness():
    c = ctx()
    source = ("Le marché porte sur la fourniture de 4500 tablettes et 320 serveurs pour un montant estimé de "
              "2 350 000 EUR, référence AO-2606-1720, livraison avant le 30/06/2026. ") * 2
    check_translations({"main_language": "FR", "local_title": "Fourniture de 4500 tablettes",
                        "notice_title": "Fourniture De 4500 Tablettes",
                        "local_description": source, "notice_summary_english": "Supply of tablets and servers."},
                       c, ai_ran=True)
    got = reasons(c)
    assert ("notice_title", "translation_missing") in got
    assert ("notice_summary_english", "translation_numbers_changed") in got
    assert ("notice_summary_english", "translation_incomplete") in got


def test_not_english_and_language_mismatch():
    c = ctx()
    check_translations({"main_language": "DE", "local_title": "Lieferung von Büromöbeln für die Stadtverwaltung",
                        "notice_title": "Lieferung von Büromöbeln für die Stadtverwaltung Berlin Mitte"}, c, ai_ran=True)
    assert ("notice_title", "translation_not_english") in reasons(c)
    c2 = ctx()
    check_translations({"main_language": "EN", "local_title": "Travaux de rénovation énergétique du gymnase municipal",
                        "local_description": "Le présent marché a pour objet la rénovation énergétique du gymnase."},
                       c2, ai_ran=False)
    assert ("main_language", "language_mismatch_suspected") in reasons(c2)
