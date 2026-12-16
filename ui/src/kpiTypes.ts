// Shapes of the KPI endpoints (app/kpi.py compute(), /kpis/baseline,
// /kpis/snapshots). Numbers are null when there is no data — never 0.

export interface FieldAccuracy {
  korrigiert: number;
  // re-submitted unchanged (an "Unsicher erkannt" reading confirmed):
  // not a correction, shown next to them
  bestaetigt?: number;
  quote_pct: number | null;
  genauigkeit_pct: number | null;
  art: "erfassung" | "preis";
}

export interface KpiDetails {
  acceptance: {
    kohorte: number;
    entwurf_erreicht: number;
    ohne_eingriff: number;
    eingriff_vor_entwurf: number;
    noch_in_bearbeitung: number;
    nicht_erreicht: number;
  };
  time_to_quote_baseline: {
    value_hours: number;
    measured_on: string;
    actor: string;
    set_at: string;
    note: string | null;
    current_hours: number | null;
    halbiert: boolean | null;
    n: number;
  } | null;
  drafts: { angebotsentwuerfe: number; rueckfrageentwuerfe: number };
  followup_coverage: {
    schwelle_eur: number;
    erster_kundenkontakt_tag: number;
    erster_kundenkontakt_quelle?: string;
    faellig: number;
    abgedeckt: number;
    per_kunden_mail: number;
    per_ergebnis: number;
    noch_nicht_faellig: number;
    offen: string[];
  };
  field_corrections: {
    positionen: number;
    felder: Record<string, FieldAccuracy>;
    texte: Record<string, number>;
  };
  clarification_loop: { runden: number; beantwortet: number };
  reply_proposals: Record<string, number>;
  win_rate_trend: {
    monat: string;
    label: string;
    gewonnen: number;
    verloren: number;
    quote_pct: number | null;
  }[];
}

export interface KpiData {
  period: { key: string; label: string; start: string | null;
            end: string | null };
  metrics: Record<string, number | null>;
  details: KpiDetails;
  definitions: Record<string, string>;
  labels: Record<string, string>;
  targets: Record<string, { op: ">=" | "<="; value: number }>;
  provisional: string[];
  provisional_note: string;
  available_periods: string[];
  computed_at: string;
}

export interface BaselineEntry {
  value_hours: number;
  measured_on: string;
  note: string | null;
  actor: string;
  set_at: string;
}

export interface BaselineData {
  current: BaselineEntry | null;
  history: BaselineEntry[];
}

export interface KpiSnapshotRow {
  id: string;
  kind: string;
  period_start: string;
  period_end: string;
  created_at: string;
  report: boolean;
}
