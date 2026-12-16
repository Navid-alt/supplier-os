"""Vendored eForms codelists (T4) — generated 2026-08-06 from the
official eForms-SDK raw files (tags 1.11.2 + 1.15.1: codelists/*.gc
+ translations/code_de.xml), never fetched at runtime. The criterion
rework happened in SDK 1.12.0: BT-747/748/749 deleted, BT-809/806/821
added, coarse selection codes replaced by 32 granular slc-* codes,
exclusion codes replaced by exg-* (group codes exg-crim/mis/natl/pmt/
sitn added in 1.13.0). Both generations are vendored — the TED
archive carries pre-1.12 notices and 1.13-based notices are accepted
until end-2027.

SELECTION_CRITERION_FAMILIES maps selection codes onto OUR criterion
family vocabulary (Art. 58-Systematik: abil/sche/sec -> technisch,
stand -> wirtschaftlich, suit -> befugt); 'other'/'slc-stand-other'
map onto their honest bucket, never a guess.
"""

# selection-criterion (BT-747 pre-1.12 coarse / BT-809 1.12+ granular)
SELECTION_CRITERION_FAMILIES = {
    "ef-stand": "eignung-wirtschaftlich",
    "other": "sonstig",
    "sui-act": "eignung-befugt",
    "tp-abil": "eignung-technisch",
    "slc-abil-facil-res": "eignung-technisch",
    "slc-abil-facil-tools": "eignung-technisch",
    "slc-abil-mgmt-env": "eignung-technisch",
    "slc-abil-mgmt-qual": "eignung-technisch",
    "slc-abil-mgmt-supply": "eignung-technisch",
    "slc-abil-qual-inst": "eignung-technisch",
    "slc-abil-qual-smp-w-autent": "eignung-technisch",
    "slc-abil-qual-smp-wo-autent": "eignung-technisch",
    "slc-abil-ref-services": "eignung-technisch",
    "slc-abil-ref-supply": "eignung-technisch",
    "slc-abil-ref-work": "eignung-technisch",
    "slc-abil-staff-qual": "eignung-technisch",
    "slc-abil-staff-tech-ctrl": "eignung-technisch",
    "slc-abil-staff-tech-work": "eignung-technisch",
    "slc-abil-staff-yrly-avg-mp": "eignung-technisch",
    "slc-abil-staff-yrly-no-mgmt": "eignung-technisch",
    "slc-abil-subc": "eignung-technisch",
    "slc-sche-env-cert-indep": "eignung-technisch",
    "slc-sche-qu-cert-indep": "eignung-technisch",
    "slc-sec-inf": "eignung-technisch",
    "slc-sec-proc": "eignung-technisch",
    "slc-sec-supply": "eignung-technisch",
    "slc-stand-ins": "eignung-wirtschaftlich",
    "slc-stand-other": "eignung-wirtschaftlich",
    "slc-stand-ratio": "eignung-wirtschaftlich",
    "slc-stand-to-avg": "eignung-wirtschaftlich",
    "slc-stand-to-gen": "eignung-wirtschaftlich",
    "slc-stand-to-spec": "eignung-wirtschaftlich",
    "slc-stand-to-spec-avg": "eignung-wirtschaftlich",
    "slc-suit-auth-mbrshp": "eignung-befugt",
    "slc-suit-reg-prof": "eignung-befugt",
    "slc-suit-reg-trade": "eignung-befugt",
}

SELECTION_CRITERION_LABELS = {
    "ef-stand": "Wirtschaftliche und finanzielle Leistungsfähigkeit",
    "other": "Sonstiges",
    "sui-act": "Eignung zur Berufsausübung",
    "tp-abil": "Technische und berufliche Leistungsfähigkeit",
    "slc-abil-facil-res": "Studien-, technische und Forschungseinrichtungen",
    "slc-abil-facil-tools": "Werkzeuge, Anlagen oder technische Ausrüstung",
    "slc-abil-mgmt-env": "Umweltmanagementmaßnahmen",
    "slc-abil-mgmt-qual": "Maßnahmen zur Sicherstellung der Qualität",
    "slc-abil-mgmt-supply": "Supply-Chain-Management",
    "slc-abil-qual-inst": "Zertifikate von Qualitätskontrollinstituten",
    "slc-abil-qual-smp-w-autent": "Muster, Beschreibungen oder Fotos mit Echtheitszertifikat für Lieferverträge",
    "slc-abil-qual-smp-wo-autent": "Muster, Beschreibungen oder Fotos ohne Echtheitszertifikat",
    "slc-abil-ref-services": "Referenzen zu bestimmten Dienstleistungen",
    "slc-abil-ref-supply": "Referenzen zu bestimmten Lieferungen",
    "slc-abil-ref-work": "Referenzen zu bestimmten Arbeiten",
    "slc-abil-staff-qual": "Relevante Bildungs- und Berufsqualifikationen",
    "slc-abil-staff-tech-ctrl": "Techniker oder technische Stellen für die Qualitätskontrolle",
    "slc-abil-staff-tech-work": "Techniker oder technische Stellen zur Durchführung der Arbeiten",
    "slc-abil-staff-yrly-avg-mp": "Durchschnittliche jährliche Belegschaft",
    "slc-abil-staff-yrly-no-mgmt": "Anzahl der Führungskräfte",
    "slc-abil-subc": "Anteil der Unterauftragsvergabe",
    "slc-sche-env-cert-indep": "Zertifikate von unabhängigen Stellen über Umweltmanagementsysteme oder -standards",
    "slc-sche-qu-cert-indep": "Zertifikate von unabhängigen Stellen über Qualitätssicherungsstandards",
    "slc-sec-inf": "Informationssicherheit",
    "slc-sec-proc": "Sicherheit bei der Verarbeitung, Speicherung und Übermittlung von klassifizierten Informationen",
    "slc-sec-supply": "Versorgungssicherheit",
    "slc-stand-ins": "Berufliche Risikohaftpflichtversicherung",
    "slc-stand-other": "Andere wirtschaftliche oder finanzielle Anforderungen",
    "slc-stand-ratio": "Finanzkennzahlen",
    "slc-stand-to-avg": "Durchschnittlicher Jahresumsatz",
    "slc-stand-to-gen": "Allgemeiner Jahresumsatz",
    "slc-stand-to-spec": "Spezifischer Jahresumsatz",
    "slc-stand-to-spec-avg": "Spezifischer durchschnittlicher Jahresumsatz",
    "slc-suit-auth-mbrshp": "Genehmigung oder Mitgliedschaft in einer bestimmten Organisation erforderlich für Dienstleistungsverträge",
    "slc-suit-reg-prof": "Eintragung in ein relevantes Berufsregister",
    "slc-suit-reg-trade": "Eintragung in das Handelsregister",
}

# exclusion-ground (pre-1.12 codes + 1.12+/1.13+ exg-* codes)
EXCLUSION_GROUND_LABELS = {
    "bankr-nat": "Der Zahlungsunfähigkeit vergleichbare Lage gemäß nationaler Rechtsvorschriften",
    "bankruptcy": "Konkurs",
    "corruption": "Korruption",
    "cred-arran": "Vergleichsverfahren",
    "crime-org": "Beteiligung an einer kriminellen Vereinigung",
    "distorsion": "Vereinbarungen mit anderen Wirtschaftsteilnehmern zur Verzerrung des Wettbewerbs",
    "envir-law": "Verstoß gegen umweltrechtliche Verpflichtungen",
    "finan-laund": "Geldwäsche oder Terrorismusfinanzierung",
    "fraud": "Betrugsbekämpfung",
    "human-traffic": "Kinderarbeit und andere Formen des Menschenhandels",
    "insolvency": "Zahlungsunfähigkeit",
    "labour-law": "Verstoß gegen arbeitsrechtliche Verpflichtungen",
    "liq-admin": "Verwaltung der Vermögenswerte durch einen Insolvenzverwalter",
    "misrepresent": "Falsche Angaben, verweigerte Informationen, die nicht in der Lage sind, die erforderlichen Unterlagen vorzulegen, und haben vertrauliche Informationen über dieses Verfahren erhalten.",
    "nati-ground": "Rein innerstaatliche Ausschlussgründe",
    "partic-confl": "Interessenkonflikt aufgrund seiner Teilnahme an dem Vergabeverfahren",
    "prep-confl": "Direkte oder indirekte Beteiligung an der Vorbereitung des Vergabeverfahrens",
    "prof-misconduct": "Schwere Verfehlung im Rahmen der beruflichen Tätigkeit",
    "sanction": "Vorzeitige Beendigung, Schadensersatz oder andere vergleichbare Sanktionen",
    "socsec-law": "Verstoß gegen sozialrechtliche Verpflichtungen",
    "socsec-pay": "Zahlung der Sozialversicherungsbeiträge",
    "susp-act": "Einstellung der gewerblichen Tätigkeit",
    "tax-pay": "Entrichtung von Steuern",
    "terr-offence": "Terroristische Straftaten oder Straftaten im Zusammenhang mit terroristischen Aktivitäten",
    "exg-crim": "Gründe im Zusammenhang mit einer strafrechtlichen Verurteilung",
    "exg-crim-corrpt": "Korruption",
    "exg-crim-fraud": "Betrug",
    "exg-crim-laund": "Geldwäsche oder Terrorismusfinanzierung",
    "exg-crim-part": "Beteiligung an einer kriminellen Vereinigung",
    "exg-crim-terror": "Terroristische Straftaten oder Straftaten im Zusammenhang mit terroristischen Aktivitäten",
    "exg-crim-traffick": "Kinderarbeit und andere Formen des Menschenhandels",
    "exg-mis": "Gründe im Zusammenhang mit Insolvenz, Interessenkonflikten oder beruflichem Fehlverhalten",
    "exg-mis-bre-env-law": "Verstoß gegen umweltrechtliche Verpflichtungen",
    "exg-mis-bre-lab-law": "Verstoß gegen arbeitsrechtliche Verpflichtungen",
    "exg-mis-bre-soc-law": "Verstoß gegen sozialrechtliche Verpflichtungen",
    "exg-mis-distortion": "Vereinbarungen mit anderen Wirtschaftsteilnehmern zur Verzerrung des Wettbewerbs",
    "exg-mis-misconduct": "Schwerwiegendes berufliches Fehlverhalten",
    "exg-mis-misrepresent": "Täuschung, Zurückhaltung von Informationen, Unfähigkeit zur Vorlage erforderlicher Unterlagen oder Erlangung vertraulicher Informationen zu dem Verfahren",
    "exg-mis-off-cond": "Delikt im Zusammenhang mit seinem beruflichen Verhalten im Bereich der Beschaffung von Verteidigungsgütern",
    "exg-mis-partic-confl": "Interessenkonflikt aufgrund seiner Teilnahme an dem Vergabeverfahren",
    "exg-mis-prep-confl": "Direkte oder indirekte Beteiligung an der Vorbereitung des Vergabeverfahrens",
    "exg-mis-sanction": "Vorzeitige Beendigung, Schadensersatz oder andere vergleichbare Sanktionen",
    "exg-mis-unrel-sec": "Mangelnde Vertrauenswürdigkeit im Hinblick auf den Ausschluss von Risiken für die Sicherheit des Landes",
    "exg-natl": "Rein innerstaatliche Ausschlussgründe",
    "exg-natl-bre-nat-law": "Verstoß gegen die in den rein innerstaatlichen Ausschlussgründen verankerten Verpflichtungen",
    "exg-pmt": "Gründe im Zusammenhang mit der Entrichtung von Steuern oder Sozialversicherungsbeiträgen",
    "exg-pmt-bre-ssc": "Verstoß gegen die Verpflichtung zur Entrichtung von Sozialversicherungsbeiträgen",
    "exg-pmt-bre-tax": "Verstoß gegen die Verpflichtung zur Entrichtung von Steuern",
    "exg-sitn": "Gründe im Zusammenhang mit der Lage des Wirtschaftsteilnehmers",
    "exg-sitn-as-susp": "Einstellung der gewerblichen Tätigkeit",
    "exg-sitn-bankr": "Konkurs",
    "exg-sitn-cred-arran": "Vergleichsverfahren",
    "exg-sitn-insolvency": "Zahlungsunfähigkeit",
    "exg-sitn-liq-admin": "Verwaltung der Vermögenswerte durch einen Insolvenzverwalter",
    "exg-sitn-other": "Der Zahlungsunfähigkeit vergleichbare Lage gemäß nationaler Rechtsvorschriften",
}

# SDK 1.12 renamed every exclusion ground (same ground, new code): a DE
# procedure's TED copy (exg-*) and its older DÖE copy (pre-1.12) named
# the SAME demand twice in one Nachweis-Check. Pairs follow the labels
# above (identical German label, or the same ground: fraud -> Betrug,
# nati-ground -> the national-law breach, socsec/tax-pay -> payment).
EXCLUSION_GROUND_SUCCESSOR = {
    "bankr-nat": "exg-sitn-other",
    "bankruptcy": "exg-sitn-bankr",
    "corruption": "exg-crim-corrpt",
    "cred-arran": "exg-sitn-cred-arran",
    "crime-org": "exg-crim-part",
    "distorsion": "exg-mis-distortion",
    "envir-law": "exg-mis-bre-env-law",
    "finan-laund": "exg-crim-laund",
    "fraud": "exg-crim-fraud",
    "human-traffic": "exg-crim-traffick",
    "insolvency": "exg-sitn-insolvency",
    "labour-law": "exg-mis-bre-lab-law",
    "liq-admin": "exg-sitn-liq-admin",
    "misrepresent": "exg-mis-misrepresent",
    "nati-ground": "exg-natl-bre-nat-law",
    "partic-confl": "exg-mis-partic-confl",
    "prep-confl": "exg-mis-prep-confl",
    "prof-misconduct": "exg-mis-misconduct",
    "sanction": "exg-mis-sanction",
    "socsec-law": "exg-mis-bre-soc-law",
    "socsec-pay": "exg-pmt-bre-ssc",
    "susp-act": "exg-sitn-as-susp",
    "tax-pay": "exg-pmt-bre-tax",
    "terr-offence": "exg-crim-terror",
}

# BT-806/BT-821 source codes (tailorings of
# document-used-in-public-procurement); epo-sub-espd 1.12-1.13,
# epo-acc-espd-request 1.14+ — accept all
CRITERIA_SOURCE_CODES = ("epo-notice", "epo-procurement-document",
                         "epo-sub-espd", "epo-acc-espd-request")

# BT-748 usage marker (pre-1.12 only; deleted in 1.12.0)
USAGE_NOT_USED = "n-used"
