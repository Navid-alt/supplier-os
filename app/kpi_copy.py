"""Localized KPI labels, printed metric definitions, and target metadata.

German is the default; English swaps text only while keeping every numeric
metric, key, and cohort definition identical.
"""

LANGS = ("de", "en")

MONTHS_DE = (
    "Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
    "August", "September", "Oktober", "November", "Dezember",
)
MONTHS_EN = (
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
)

PROVISIONAL_NOTE = "Definition vorläufig — fachliche Freigabe ausstehend"
PROVISIONAL_NOTE_EN = "Definition provisional — pending domain sign-off"

# app.followups.first_customer_touch sources (details.followup_coverage)
TOUCH_SOURCE_EN = {
    "Einstellung": "setting",
    "Kadenz": "cadence",
    "Standard": "default",
    "Aufruf": "call",
}

TARGETS = {
    "acceptance_no_touch_pct": {"op": ">=", "value": 70},
    "followup_coverage_pct": {"op": ">=", "value": 100},
    "time_to_quote_vs_baseline_pct": {"op": "<=", "value": 50},
}
PROVISIONAL = ("guardrail_catches", "eur_protected")

LABELS = {
    "inquiries_received": "Anfragen eingegangen",
    "drafts_created": "Entwürfe erstellt",
    "acceptance_no_touch_pct": "Entwurf ohne manuelle Erfassung (%)",
    "time_to_quote_hours_median": "Zeit bis Angebot (Median, Stunden)",
    "time_to_quote_vs_baseline_pct": "Zeit bis Angebot vs. Ausgangswert (%)",
    "quotes_sent": "Angebote versendet",
    "win_rate_pct": "Gewinnquote (%)",
    "sent_value_eur": "Angebotsvolumen (EUR netto)",
    "won_value_eur": "Gewonnenes Volumen (EUR netto)",
    "followup_coverage_pct": "Nachfass-Abdeckung > Schwelle (%)",
    "touch_rate_pct": "Korrekturquote Positionen (%)",
    "auto_match_rate_pct": "Automatische Zuordnung (%)",
    "clarification_rate_pct": "Rückfragequote (%)",
    "clarification_loop_hours_median": "Rückfrage-Schleife (Median, Stunden)",
    "corrections_total": "Korrekturen",
    "guardrail_alerts": "Preis-Alarme in versendeten Angeboten",
    "guardrail_catches": "Preis-Alarme mit Nachbesserung",
    "eur_protected": "Geschützter Betrag (EUR netto)",
    "reply_proposal_agreement_pct": "Antwort-Vorschläge bestätigt (%)",
    "acceptance": "Aufschlüsselung Entwurf ohne Erfassung",
    "time_to_quote_baseline": "Ausgangswert Zeit bis Angebot",
    "drafts": "Entwürfe nach Art",
    "followup_coverage": "Aufschlüsselung Nachfass-Abdeckung",
    "field_corrections": "Korrekturen je Feld (Genauigkeit)",
    "clarification_loop": "Rückfrage-Runden",
    "reply_proposals": "Antwort-Vorschläge",
    "win_rate_trend": "Gewinnquote je Monat",
}

DEFINITIONS = {
    "inquiries_received":
        "Anzahl Vorgänge, deren Genesis-Ereignis (Eingang) im Zeitraum "
        "liegt.",
    "drafts_created":
        "Prüfbare Entwürfe, die im Zeitraum entstanden sind: "
        "Angebotsentwürfe (Ereignis pricing -> in_review) plus Rückfrage-"
        "Entwürfe (neue Rückfrage-Runde).",
    "acceptance_no_touch_pct":
        "Vorgänge mit Eingang im Zeitraum, die einen prüfbaren Entwurf "
        "(in_review oder Rückfrage-Entwurf) erreicht haben, OHNE dass "
        "vorher eine Korrektur erfasst wurde / alle Vorgänge mit Eingang "
        "im Zeitraum * 100. Noch laufende Vorgänge zählen im Nenner mit "
        "(streng). Zielwert: >= 70 %.",
    "time_to_quote_hours_median":
        "Median der Stunden von Eingang (Genesis-Ereignis) bis zum ersten "
        "Angebotsversand (Ereignis -> sent). Kohorte: Vorgänge, deren "
        "erstes Angebot im Zeitraum versendet wurde.",
    "time_to_quote_vs_baseline_pct":
        "Median Zeit bis Angebot / hinterlegter Diagnose-Ausgangswert * "
        "100. <= 50 % heißt halbiert (Zielwert). Ohne Ausgangs"
        "wert leer.",
    "quotes_sent":
        "Anzahl Vorgänge, deren erstes Angebot im Zeitraum versendet "
        "wurde (erstes Ereignis -> sent).",
    "win_rate_pct":
        "gewonnen / (gewonnen + verloren) * 100, gezählt nach dem Monat "
        "der Ergebnis-Erfassung (Ereignis -> won/lost). Offene Angebote "
        "zählen nicht.",
    "sent_value_eur":
        "Summe total_net der jeweils letzten Angebotsversion aller "
        "Vorgänge in sent/won/lost, deren erstes Angebot im Zeitraum "
        "versendet wurde.",
    "won_value_eur":
        "Summe total_net der letzten Angebotsversion aller Vorgänge, die "
        "im Zeitraum als gewonnen erfasst wurden.",
    "followup_coverage_pct":
        "Versendete Angebote über der Wertschwelle (Nettosumme der "
        "versendeten Version), deren erster Kundenkontakt fällig ist "
        "(Versand + Tag des ersten Kunden-Nachfassens): Anteil mit "
        "mindestens einer weiteren Kunden-Mail nach dem Angebot ODER "
        "einem erfassten Ergebnis vor dieser Fälligkeit, * 100. Kohorte: "
        "Versandmonat. Noch nicht fällige zählen nicht. Ziel: 100 %.",
    "touch_rate_pct":
        "Positionen mit mindestens einer menschlichen Korrektur (Spec- "
        "oder Zuordnungs-Korrektur) / alle Positionen der Vorgänge, die "
        "in_review im Zeitraum erstmals erreicht haben, * 100. Eine "
        "Bestätigung (Wert unverändert erneut gesetzt, z. B. 'Unsicher "
        "erkannt' bestätigt) ist keine Korrektur. Der ehrliche "
        "Genauigkeits-Indikator auf echtem Verkehr.",
    "auto_match_rate_pct":
        "automatisch zugeordnete Positionen / (auto + offen + ohne "
        "Treffer) * 100, aus den Details der Ereignisse matching -> "
        "pricing im Zeitraum.",
    "clarification_rate_pct":
        "Vorgänge mit mindestens einer Rückfrage-Runde / Vorgänge, die "
        "gap_check im Zeitraum erstmals erreicht haben, * 100.",
    "clarification_loop_hours_median":
        "Median der Stunden vom Versand einer Rückfrage (Ereignis -> "
        "awaiting_clarification mit Runde; bei einer vom Prüfer "
        "angeforderten Runde der tatsächliche Mail-Versand) bis die "
        "Kundenantwort "
        "eingearbeitet ist (nächstes extracting -> gap_check nach der "
        "Antwort). Kohorte: Versandmonat; unbeantwortete Runden zählen "
        "nicht (Anzahl separat).",
    "corrections_total":
        "Anzahl Korrektur-Einträge (append-only Log) mit Zeitstempel im "
        "Zeitraum, ohne Bestätigungen (alter = neuer Wert).",
    "guardrail_alerts":
        "Positionen versendeter Angebote (Kohorte: Versandmonat), bei "
        "denen in einer Version bis zur versendeten ein Preis-Alarm "
        "ausgelöst wurde: Margen-Untergrenze, Rabatt-Anomalie oder "
        "Abweichung von der Rabatt-Historie des Kunden.",
    "guardrail_catches":
        "Davon Positionen, deren Zeilenwert in der versendeten Version "
        "HÖHER ist als in der ersten alarmierten Version. "
        + PROVISIONAL_NOTE + ".",
    "eur_protected":
        "Summe über diese Positionen: Zeilenwert der versendeten Version "
        "minus Zeilenwert der ersten alarmierten Version (EUR netto). "
        "Auch eine Spec-Korrektur kann den Zeilenwert bewegen. "
        + PROVISIONAL_NOTE + ".",
    "reply_proposal_agreement_pct":
        "Antwort-Vorschläge 'gewonnen'/'verloren' aus der Klassifikation "
        "von Kundenantworten (Kohorte: Vorschlagsmonat), bei denen danach "
        "ein Mensch das Ergebnis erfasst hat: Anteil, bei dem das "
        "erfasste Ergebnis dem Vorschlag entspricht, * 100.",
    "acceptance":
        "Kohorte (Eingang im Zeitraum), davon Entwurf erreicht, davon "
        "ohne Eingriff, Eingriff vor dem Entwurf, noch in Bearbeitung.",
    "time_to_quote_baseline":
        "Der hinterlegte Diagnose-Ausgangswert (Stunden, Messdatum, wer "
        "ihn gesetzt hat). Jede Änderung ist ein neuer Eintrag; der "
        "neueste gilt.",
    "drafts":
        "Aufteilung der Entwürfe im Zeitraum in Angebots- und "
        "Rückfrage-Entwürfe.",
    "followup_coverage":
        "Fällige, abgedeckte (per Kunden-Mail / per Ergebnis), noch nicht "
        "fällige und offene Angebote über der Wertschwelle.",
    "field_corrections":
        "Je Feld: Positionen mit mindestens einer Korrektur dieses Feldes "
        "/ alle Positionen der Vorgänge, die in_review im Zeitraum "
        "erstmals erreicht haben; Genauigkeit = 100 % minus Korrektur"
        "quote. Bestätigt = Positionen, deren Wert der Prüfer unverändert "
        "bestätigt hat (z. B. 'Unsicher erkannt') — keine Korrektur, "
        "senkt die Genauigkeit nicht. Preisfelder (Einzelpreis, Rabatt) "
        "sind Entscheidungen, keine Lesefehler, und werden getrennt "
        "ausgewiesen.",
    "clarification_loop":
        "Rückfrage-Runden mit Versand im Zeitraum und davon beantwortete. "
        "Vom Prüfer angeforderte Runden zählen erst mit dem Versand der "
        "Mail.",
    "reply_proposals":
        "Klassifizierte Kundenantworten im Zeitraum nach Vorschlag.",
    "win_rate_trend":
        "Gewinnquote je Kalendermonat (Monat der Ergebnis-Erfassung), "
        "die zwölf Monate bis zum gewählten Zeitraum.",
}

LABELS_EN = {
    "inquiries_received": "Inquiries received",
    "drafts_created": "Drafts created",
    "acceptance_no_touch_pct": "Draft without manual capture (%)",
    "time_to_quote_hours_median": "Time to quote (median, hours)",
    "time_to_quote_vs_baseline_pct": "Time to quote vs. baseline (%)",
    "quotes_sent": "Quotes sent",
    "win_rate_pct": "Win rate (%)",
    "sent_value_eur": "Quoted volume (EUR net)",
    "won_value_eur": "Won volume (EUR net)",
    "followup_coverage_pct": "Follow-up coverage > threshold (%)",
    "touch_rate_pct": "Position correction rate (%)",
    "auto_match_rate_pct": "Automatic matching (%)",
    "clarification_rate_pct": "Clarification rate (%)",
    "clarification_loop_hours_median": "Clarification loop (median, hours)",
    "corrections_total": "Corrections",
    "guardrail_alerts": "Price alarms in sent quotes",
    "guardrail_catches": "Price alarms with a correction",
    "eur_protected": "Protected amount (EUR net)",
    "reply_proposal_agreement_pct": "Reply proposals confirmed (%)",
    "acceptance": "Breakdown draft without capture",
    "time_to_quote_baseline": "Time-to-quote baseline",
    "drafts": "Drafts by kind",
    "followup_coverage": "Breakdown follow-up coverage",
    "field_corrections": "Corrections per field (accuracy)",
    "clarification_loop": "Clarification rounds",
    "reply_proposals": "Reply proposals",
    "win_rate_trend": "Win rate per month",
}

DEFINITIONS_EN = {
    "inquiries_received":
        "Number of inquiries whose genesis event (receipt) lies in the "
        "period.",
    "drafts_created":
        "Reviewable drafts created in the period: quote drafts (event "
        "pricing -> in_review) plus clarification drafts (new "
        "clarification round).",
    "acceptance_no_touch_pct":
        "Inquiries received in the period that reached a reviewable "
        "draft (in_review or a clarification draft) WITHOUT a correction "
        "recorded before it / all inquiries received in the period * "
        "100. Inquiries still in progress count in the denominator "
        "(strict). Target: >= 70 %.",
    "time_to_quote_hours_median":
        "Median of the hours from receipt (genesis event) to the first "
        "quote send (event -> sent). Cohort: inquiries whose first quote "
        "was sent in the period.",
    "time_to_quote_vs_baseline_pct":
        "Median time to quote / recorded diagnostic baseline * 100. "
        "<= 50 % means halved (target). Empty without a "
        "baseline.",
    "quotes_sent":
        "Number of inquiries whose first quote was sent in the period "
        "(first event -> sent).",
    "win_rate_pct":
        "won / (won + lost) * 100, counted by the month the outcome was "
        "recorded (event -> won/lost). Open quotes do not count.",
    "sent_value_eur":
        "Sum of total_net of the latest quote version of all inquiries "
        "in sent/won/lost whose first quote was sent in the period.",
    "won_value_eur":
        "Sum of total_net of the latest quote version of all inquiries "
        "recorded as won in the period.",
    "followup_coverage_pct":
        "Sent quotes above the value threshold (net total of the sent "
        "version) whose first customer touch is due (send + day of the "
        "first customer follow-up): share with at least one further "
        "customer mail after the quote OR a recorded outcome before that "
        "due date, * 100. Cohort: send month. Not-yet-due quotes do not "
        "count. Target: 100 %.",
    "touch_rate_pct":
        "Positions with at least one human correction (spec or match "
        "correction) / all positions of the inquiries that first reached "
        "in_review in the period, * 100. A confirmation (value re-set "
        "unchanged, e.g. an 'uncertain reading' confirmed) is not a "
        "correction. The honest accuracy indicator on real traffic.",
    "auto_match_rate_pct":
        "automatically matched positions / (auto + open + no hit) * 100, "
        "from the details of the events matching -> pricing in the "
        "period.",
    "clarification_rate_pct":
        "Inquiries with at least one clarification round / inquiries "
        "that first reached gap_check in the period, * 100.",
    "clarification_loop_hours_median":
        "Median of the hours from sending a clarification (event -> "
        "awaiting_clarification with a round; for a round requested by "
        "the reviewer the actual mail send) until the customer's reply "
        "is merged (next extracting -> gap_check after the reply). "
        "Cohort: send month; unanswered rounds do not count (number "
        "reported separately).",
    "corrections_total":
        "Number of correction entries (append-only log) with a timestamp "
        "in the period, excluding confirmations (old = new value).",
    "guardrail_alerts":
        "Positions of sent quotes (cohort: send month) on which a price "
        "alarm fired in any version up to the sent one: margin floor, "
        "discount anomaly or deviation from the customer's discount "
        "history.",
    "guardrail_catches":
        "Of those, positions whose line value in the sent version is "
        "HIGHER than in the first alarmed version. "
        + PROVISIONAL_NOTE_EN + ".",
    "eur_protected":
        "Sum over these positions: line value of the sent version minus "
        "line value of the first alarmed version (EUR net). A spec "
        "correction can move the line value too. "
        + PROVISIONAL_NOTE_EN + ".",
    "reply_proposal_agreement_pct":
        "Reply proposals 'won'/'lost' from the classification of customer "
        "replies (cohort: proposal month) for which a human recorded the "
        "outcome afterwards: share where the recorded outcome matches "
        "the proposal, * 100.",
    "acceptance":
        "Cohort (received in the period), of which reached a draft, of "
        "which without intervention, intervention before the draft, "
        "still in progress.",
    "time_to_quote_baseline":
        "The recorded diagnostic baseline (hours, measurement date, who "
        "set it). Every change is a new entry; the newest applies.",
    "drafts":
        "Split of the period's drafts into quote and clarification "
        "drafts.",
    "followup_coverage":
        "Due, covered (by customer mail / by outcome), not-yet-due and "
        "open quotes above the value threshold.",
    "field_corrections":
        "Per field: positions with at least one correction of this field "
        "/ all positions of the inquiries that first reached in_review "
        "in the period; accuracy = 100 % minus correction rate. "
        "Confirmed = positions whose value the reviewer confirmed "
        "unchanged (e.g. an 'uncertain reading') — not a correction, "
        "does not lower the accuracy. Price fields (unit price, "
        "discount) are decisions, not reading errors, and are reported "
        "separately.",
    "clarification_loop":
        "Clarification rounds sent in the period and how many of them "
        "were answered. Rounds requested by the reviewer count only once "
        "the mail is sent.",
    "reply_proposals":
        "Classified customer replies in the period by proposal.",
    "win_rate_trend":
        "Win rate per calendar month (month the outcome was recorded), "
        "the twelve months up to the selected period.",
}
