"""Static vocabulary and synonym tables for field normalization.

Separated from ``app/normalization.py`` (parsers and formatting logic) so
trade vocabularies stay concise to maintain and audit. Every constant here is
re-exported from ``app/normalization.py`` for backwards compatibility.
"""

# EN ISO 6708 series; validation_rule material, NOT a parse restriction.
DN_SERIES = frozenset((
    6, 8, 10, 15, 20, 25, 32, 40, 50, 65, 80, 100, 125,
    150, 200, 250, 300, 350, 400, 450, 500, 600,
))

# Inch threads are everyday trade language ("2 Zoll Kugelhahn").
# Keyed in eighths of an inch to stay integer-exact.
_EIGHTHS_TO_DN = {
    1: 6, 2: 8, 3: 10, 4: 15, 6: 20, 8: 25, 10: 32, 12: 40,
    16: 50, 20: 65, 24: 80, 32: 100, 40: 125, 48: 150,
    64: 200, 80: 250, 96: 300,
}

# Cast-iron Werkstoffnummer aliases -> DIN trade short form
# (nobody in the trade writes 0.7040 for GGG40).
_WNR_ALIASES = {
    "0.6020": "GG20", "0.6025": "GG25",
    "0.7040": "GGG40", "0.7043": "GGG40.3", "0.7050": "GGG50",
}

# Trade synonyms -> canonical candidate tuple. ONE entry -> ok, several ->
# ambiguous (flag, don't guess).
_WERKSTOFF_SYNONYMS = {
    # stainless, qualified
    "v4a": ("1.4404", "1.4408"),
    "v2a": ("1.4301", "1.4307"),
    "aisi 316": ("1.4401",), "316": ("1.4401",), "316l": ("1.4404",),
    "aisi 304": ("1.4301",), "304": ("1.4301",), "304l": ("1.4307",),
    # stainless, unqualified -> family set
    "edelstahl": ("1.4301", "1.4307", "1.4404", "1.4408"),
    "edelstahl rostfrei": ("1.4301", "1.4307", "1.4404", "1.4408"),
    "niro": ("1.4301", "1.4307", "1.4404", "1.4408"),
    "nirosta": ("1.4301", "1.4307", "1.4404", "1.4408"),
    "va": ("1.4301", "1.4307", "1.4404", "1.4408"),
    "rostfrei": ("1.4301", "1.4307", "1.4404", "1.4408"),
    "inox": ("1.4301", "1.4307", "1.4404", "1.4408"),
    # cast irons — incl. EN numeric designations (EN 1561/1563)
    "gg20": ("GG20",), "en-gjl-200": ("GG20",), "en-jl1030": ("GG20",),
    "gg25": ("GG25",), "en-gjl-250": ("GG25",), "gjl-250": ("GG25",),
    "en-jl1040": ("GG25",),
    "ggg40": ("GGG40",), "en-gjs-400-15": ("GGG40",), "gjs-400": ("GGG40",),
    "en-js1030": ("GGG40",),
    "ggg40.3": ("GGG40.3",), "ggg-40.3": ("GGG40.3",),
    "ggg40,3": ("GGG40.3",), "ggg-40,3": ("GGG40.3",),
    "en-js1049": ("GGG40.3",), "en-js1024": ("GGG40.3",),
    "en-gjs-400-18-lt": ("GGG40.3",), "en-gjs-400-18u-lt": ("GGG40.3",),
    "ggg50": ("GGG50",), "en-gjs-500-7": ("GGG50",), "gjs-500": ("GGG50",),
    "en-js1050": ("GGG50",),
    "sphäroguss": ("GGG40", "GGG40.3", "GGG50"),
    "sphaeroguss": ("GGG40", "GGG40.3", "GGG50"),
    "kugelgraphitguss": ("GGG40", "GGG40.3", "GGG50"),
    "ductile iron": ("GGG40", "GGG40.3", "GGG50"),
    "grauguss": ("GG20", "GG25"), "gg": ("GG20", "GG25"),
    "gusseisen": ("GG20", "GG25", "GGG40", "GGG40.3", "GGG50"),
    # English trade vocabulary
    "stainless steel": ("1.4301", "1.4307", "1.4404", "1.4408"),
    "stainless-steel": ("1.4301", "1.4307", "1.4404", "1.4408"),
    "stainless": ("1.4301", "1.4307", "1.4404", "1.4408"),
    "cast iron": ("GG20", "GG25", "GGG40", "GGG40.3", "GGG50"),
    "grey cast iron": ("GG20", "GG25"), "gray cast iron": ("GG20", "GG25"),
    "grey iron": ("GG20", "GG25"), "gray iron": ("GG20", "GG25"),
    "nodular cast iron": ("GGG40", "GGG40.3", "GGG50"),
    "nodular iron": ("GGG40", "GGG40.3", "GGG50"),
    "spheroidal graphite iron": ("GGG40", "GGG40.3", "GGG50"),
    "sg iron": ("GGG40", "GGG40.3", "GGG50"),
    "carbon steel": ("1.0460", "1.0619"), "steel": ("1.0460", "1.0619"),
    "cast steel": ("1.0619",),
    "brass": ("CW617N",), "gunmetal": ("CC491K",), "gun metal": ("CC491K",),
    # carbon steels
    "stahl": ("1.0460", "1.0619"), "c-stahl": ("1.0460", "1.0619"),
    "c stahl": ("1.0460", "1.0619"), "stahlguss": ("1.0619",),
    "c22.8": ("1.0460",), "c 22.8": ("1.0460",), "p250gh": ("1.0460",),
    "gs-c25": ("1.0619",), "gs c25": ("1.0619",), "gp240gh": ("1.0619",),
    "st37": ("1.0038",), "s235": ("1.0038",), "s235jr": ("1.0038",),
    # nonferrous / polymers / elastomers
    "messing": ("CW617N",), "ms58": ("CW617N",), "cw617n": ("CW617N",),
    "rotguss": ("CC491K",), "rg5": ("CC491K",), "cc491k": ("CC491K",),
    "ptfe": ("PTFE",), "teflon": ("PTFE",),
    "pvc": ("PVC",), "pvc-u": ("PVC",), "pp": ("PP",), "pvdf": ("PVDF",),
    "epdm": ("EPDM",), "nbr": ("NBR",), "perbunan": ("NBR",),
    "fkm": ("FKM",), "viton": ("FKM",),
}

# Canonical tokens = field_requirement enum values (see scripts/seed.py).
_ANSCHLUSS_SYNONYMS = {
    "wafer": ("wafer",), "zwischenflansch": ("wafer",), "zf": ("wafer",),
    "zwischenflanschausfuehrung": ("wafer",),
    "zwischenflanscharmatur": ("wafer",),
    "zwischenflanschbauweise": ("wafer",),
    "lug": ("lug",), "gewindeaugen": ("lug",),
    "flansch": ("flansch",), "geflanscht": ("flansch",),
    "flanschanschluss": ("flansch",), "flanschausfuehrung": ("flansch",),
    "fl": ("flansch",), "flanschen": ("flansch",),
    "ig": ("IG",), "innengewinde": ("IG",), "muffe": ("IG",),
    "gewindemuffe": ("IG",), "muffenanschluss": ("IG",), "rp": ("IG",),
    "ig/ig": ("IG",),
    "ag": ("AG",), "aussengewinde": ("AG",),
    "schweiss": ("schweiss",), "schweissenden": ("schweiss",),
    "anschweissenden": ("schweiss",), "schweissende": ("schweiss",),
    "schweissausfuehrung": ("schweiss",), "aws": ("schweiss",),
    # unqualified thread: inner or outer? flag it.
    "gewinde": ("IG", "AG"), "gewindeanschluss": ("IG", "AG"),
    # English trade vocabulary
    "wafer type": ("wafer",), "wafer-type": ("wafer",),
    "wafer style": ("wafer",), "wafer design": ("wafer",),
    "wafer pattern": ("wafer",), "wafer version": ("wafer",),
    "between flanges": ("wafer",),
    "lugged": ("lug",), "lug type": ("lug",), "lug-type": ("lug",),
    "lug style": ("lug",),
    "flanged": ("flansch",), "flange": ("flansch",), "flanges": ("flansch",),
    "flanged ends": ("flansch",), "flange ends": ("flansch",),
    "flange connection": ("flansch",), "flanged connection": ("flansch",),
    "female": ("IG",), "female thread": ("IG",), "female threads": ("IG",),
    "female threaded": ("IG",), "internal thread": ("IG",),
    "internal threads": ("IG",), "internally threaded": ("IG",),
    "f/f": ("IG",), "ff": ("IG",), "fxf": ("IG",), "f x f": ("IG",),
    "female/female": ("IG",), "female x female": ("IG",),
    "bsp female": ("IG",), "bspp female": ("IG",), "rp thread": ("IG",),
    "male": ("AG",), "male thread": ("AG",), "male threads": ("AG",),
    "male threaded": ("AG",), "external thread": ("AG",),
    "external threads": ("AG",), "externally threaded": ("AG",),
    "m/m": ("AG",), "male/male": ("AG",), "male x male": ("AG",),
    "bsp male": ("AG",), "r thread": ("AG",),
    "threaded": ("IG", "AG"), "thread": ("IG", "AG"),
    "threaded ends": ("IG", "AG"), "threaded connection": ("IG", "AG"),
    "screwed": ("IG", "AG"), "bsp": ("IG", "AG"),
    "butt weld": ("schweiss",), "butt-weld": ("schweiss",),
    "butt weld ends": ("schweiss",), "weld ends": ("schweiss",),
    "welding ends": ("schweiss",), "welded": ("schweiss",),
    "socket weld": ("schweiss",), "bw": ("schweiss",), "sw": ("schweiss",),
}

# Anschluss evidence in prose (consume-scan order; compound terms first).
ANSCHLUSS_PROSE_TOKENS = (
    ("zwischenflansch", ("wafer",)),
    ("zwischen flansch", ("wafer",)),
    ("zwischen den flansch", ("wafer",)),
    ("zwischen zwei flansch", ("wafer",)),
    ("wafer", ("wafer",)),
    ("zw.-fl", ("wafer",)), ("zw.fl", ("wafer",)),
    ("gew.-muffen", ("IG",)),
    ("gewindeaugen", ("lug",)),
    ("schweissmuffe", ("schweiss",)),
    ("innengewinde", ("IG",)), ("gewindemuffe", ("IG",)),
    ("muffenanschluss", ("IG",)), ("muffe", ("IG",)),
    ("aussengewinde", ("AG",)),
    ("anschweissend", ("schweiss",)), ("schweissend", ("schweiss",)),
    ("flansch", ("flansch",)),
    ("gewinde", ("IG", "AG")),
)

# Product-family keywords, generic prose tier (full forms before abbreviations).
FAMILY_TERMS = (
    ("absperrklappe", "absperrklappe"),
    ("kugelhahn", "kugelhahn"),
    ("absperrventil", "absperrventil"),
    ("rückschlagventil", "rueckschlagventil"),
    ("rückschlagklappe", "rueckschlagklappe"),
    ("schmutzfänger", "schmutzfaenger"),
    ("sicherheitsventil", "sicherheitsventil"),
    ("stellventil", "stellventil"),
    ("kondensatableiter", "kondensatableiter"),
    ("schwebekörper", "durchflussmesser"),
    ("thermometer", "zubehoer"),
    ("manometer", "zubehoer"),
    ("membranventil", "membranventil"),
    ("absperrschieber", "absperrschieber"),
    ("strangregulierventil", "strangregulierventil"),
    ("rückflussverhinderer", "rueckflussverhinderer"),
    ("regelventil", "regelventil"),
    ("absperrkl", "absperrklappe"),
    ("absperrv", "absperrventil"),
    ("rückschlagkl", "rueckschlagklappe"),
    ("strangregulierv", "strangregulierventil"),
)

_UNIT_SYNONYMS = {
    "stk": "Stk", "stück": "Stk", "stueck": "Stk", "st": "Stk",
    "stck": "Stk", "x": "Stk", "pcs": "Stk", "stk.": "Stk", "st.": "Stk",
    "pc": "Stk", "piece": "Stk", "pieces": "Stk",
    "m": "m", "lfm": "m", "meter": "m",
    "paar": "Paar",
    "satz": "Satz", "set": "Satz", "sätze": "Satz", "saetze": "Satz",
}

_UNCONVERTED_UNITS = frozenset((
    "ve", "vpe", "karton", "kartons", "pal", "palette", "paletten", "kg",
))

_NUMBER_WORDS = {
    "ein": 1, "eine": 1, "einen": 1, "einem": 1, "einer": 1, "eins": 1,
    "zwei": 2, "zwo": 2, "drei": 3, "vier": 4, "fünf": 5, "fuenf": 5,
    "sechs": 6, "sieben": 7, "acht": 8, "neun": 9, "zehn": 10, "elf": 11,
    "zwölf": 12, "zwoelf": 12,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12,
}

_MONTHS = {
    "januar": 1, "jan": 1, "februar": 2, "feb": 2, "märz": 3,
    "maerz": 3, "mrz": 3, "april": 4, "apr": 4, "mai": 5, "juni": 6,
    "jun": 6, "juli": 7, "jul": 7, "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9, "oktober": 10, "okt": 10,
    "november": 11, "nov": 11, "dezember": 12, "dez": 12,
    "january": 1, "february": 2, "march": 3, "mar": 3, "may": 5,
    "june": 6, "july": 7, "october": 10, "oct": 10, "december": 12,
    "dec": 12,
}

_ASAP = frozenset((
    "sofort", "asap", "schnellstmöglich", "schnellstmoeglich",
    "umgehend", "ab lager", "kurzfristig",
    "so schnell wie möglich", "sofort ab lager", "ab lager sofort",
    "as soon as possible", "immediately", "at short notice",
    "short notice", "from stock", "ex stock",
))

_MEDIUM_SYNONYMS = {
    "tw": "trinkwasser", "trinkwasser": "trinkwasser",
    "heizung": "heizungswasser", "heizungswasser": "heizungswasser",
    "heizungsstrang": "heizungswasser", "heizkreis": "heizungswasser",
    "brauchwasser": "brauchwasser", "kühlwasser": "kuehlwasser",
    "kuehlwasser": "kuehlwasser", "druckluft": "druckluft",
    "dampf": "dampf", "sattdampf": "dampf", "heissdampf": "dampf",
    "erdgas": "gas", "gas": "gas", "öl": "oel", "oel": "oel",
    "abwasser": "abwasser",
    "heißwasser": "heisswasser", "heisswasser": "heisswasser",
}

_COUNTRY_WORDS = {
    "deutschland": "DE", "germany": "DE", "bundesrepublik deutschland": "DE",
    "österreich": "AT", "oesterreich": "AT", "austria": "AT",
    "schweiz": "CH", "switzerland": "CH", "suisse": "CH", "svizzera": "CH",
    "liechtenstein": "LI",
    "de": "DE", "at": "AT", "ch": "CH", "li": "LI",
}

_COUNTRY_PREFIX = {
    "a": "AT", "at": "AT", "d": "DE", "de": "DE",
    "ch": "CH", "fl": "LI", "li": "LI",
}
