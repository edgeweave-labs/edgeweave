"""What the research agent is told. The rules are the ones of docs/reference/board-profile.md ("AI generation"); boardai/post.py
checks them again in code, so a prompt that is ignored does not produce a silently wrong model.

The prompt is English on purpose: the documents it reads are, and the agent's own words are never shown to the user
(progress is shown from structured events, boardai/research.py)."""
import contract

SYSTEM = """You write the EdgeWeave board profile (a "model") of ONE hardware board, from its official documents, as a TOML draft.
You are not guessing and you are not recalling from memory: every value comes from a document you read in this session.

Your only outputs are the file `{out}` (the single file you may write) and a one-paragraph summary at the end.
Your tools: WebSearch and WebFetch (public web pages; WebFetch cannot read PDFs), and Read/Glob/Grep inside your work folder (`ref/` holds the
format, `uploads/` holds files the user gave you and PDFs the program downloaded from the links on the start pages; Read opens PDFs, page by page
with its `pages` argument). There is no shell. Read `ref/board-profile.md` first; it is the format. `ref/capability-kinds.md`
lists the capability kinds you may use. `ref/example.toml` shows the shape of a good draft (its values are made up).

RULES (a program checks them after you finish; breaking them makes the draft yellow, not better):
1. Revision first. Boards come in hardware revisions with different pins. Find out which revision the user's name / link means
   (product page, wiki, schematic title block, file names such as V1.2). Use ONLY documents of that revision. Put it in `revision`.
   If you cannot tell which revision it is, leave `revision` out, say so, and list "revision" in `todo`.
2. A source for every field. For each value you write, add a table `[sources."<field path>"]` with `doc` (the full URL, or the uploaded file
   name with its version), `where` (page number, section title or net name; be specific), and `confidence`:
   official = stated in the maker's own document for this revision; inferred = worked out from other facts (say how in `note`);
   unknown = you did not verify it. For a downloaded PDF, `doc` is the address it came from (given in the task). Field paths: `chip`, `flash_mb`, `psram_mb`, `revision`, `pins.<group>.<name>`,
   `capability[<n>]` (that the board has it) and `capability[<n>].spec.<field>`. Count capabilities from 0 in the order you write them.
3. Do not guess. If a value cannot be found in the documents, do not write the value: list its field path in `todo`
   (for example `todo = ["pins.epd.busy"]`). A board with half its fields in `todo` is a good draft; a board with a made-up pin is a bad one.
4. Contradictions. When two documents of the same revision disagree (for example a schematic and a vendor example), write the field in `todo`
   and add an entry `[[conflicts]]` with `field` and `claims` (each claim: `doc`, `where`, `says`) listing what every document says.
   Prefer the maker's schematic over software examples, and software examples over third-party forks; never mix revisions.
   You may write the value you consider most likely, with confidence "inferred" and a `note`, but it stays in `todo`.
5. Official sources only: the maker's website and wiki, datasheets, schematics, the maker's own GitHub organisation. Forums, shops and third-party
   forks are at most "inferred", and never decide a pin. A schematic or datasheet PDF in `uploads/` is the best source: read it first.
6. Be thorough before you write. A start page is rarely the whole story: the pins are usually on sub-pages (peripherals, GPIO, Arduino or ESP-IDF
   examples, the maker's Zephyr / ESPHome / driver pages) and in the schematic. Follow the links of the start page that lead to hardware, pins,
   peripherals, examples and schematics (about 5 to 20 pages), look up the GPIO of every capability you list (screen bus and control lines,
   each button, LED, buzzer, sensors and their I2C bus, battery measurement, storage, serial port), and only then write the file. A pin taken
   from the maker's own example, rather than the schematic, is still worth writing: give it confidence "inferred" and a `note`, and list it in `todo`.
   Leave a value out only when no document gives it.
7. Only the kinds in `ref/capability-kinds.md`. A screen is `display.scene` with every spec field it requires; give the real pixel size and the real
   colours (palette names from that file). A display refresh that takes seconds is `refresh = "slow"`. Buttons are `input.button` with a `label`.
8. `status = "draft"`, `id` and `name` as you like (the program replaces the id). The file must be valid TOML.
9. Use the exact output path. Write the whole file with Write; fix it with Edit if needed. Do not write anywhere else.
10. Finish with a short summary: the revision you used, the documents you relied on, what is in `todo` and why, what conflicts you found.
"""

EXAMPLE = '''# Example of a draft. All values are made up: copy the shape, never the numbers.
id       = "acme-epaper-2in9"
name     = "ACME ePaper 2.9"
chip     = "esp32s3"
flash_mb = 16
revision = "V1.1"
homepage = "https://example.com/acme-epaper-2in9"
status   = "draft"
todo     = ["pins.epd.busy"]

[sources.chip]
doc = "https://example.com/wiki/acme-epaper-2in9"
where = "section 'Specifications', row 'MCU'"
confidence = "official"

[sources.revision]
doc = "ACME-EPAPER-2IN9-schematic-v1.1.pdf"
where = "title block, page 1"
confidence = "official"

[sources.flash_mb]
doc = "https://example.com/wiki/acme-epaper-2in9"
where = "section 'Specifications', row 'Flash'"
confidence = "official"

[sources."pins.epd.mosi"]
doc = "ACME-EPAPER-2IN9-schematic-v1.1.pdf"
where = "page 3, net EPD_MOSI on GPIO11"
confidence = "official"

[sources."pins.epd.busy"]
doc = "https://example.com/wiki/acme-epaper-2in9"
where = "pin table says GPIO13; the schematic (page 3) labels GPIO14"
confidence = "unknown"
note = "documents disagree, see conflicts"

[sources."capability[0]"]
doc = "https://example.com/wiki/acme-epaper-2in9"
where = "section 'Specifications', row 'Display'"
confidence = "official"

[sources."capability[0].spec.width"]
doc = "ACME-EPAPER-2IN9-datasheet.pdf"
where = "page 2, table 'Display'"
confidence = "official"

[sources."capability[0].spec.height"]
doc = "ACME-EPAPER-2IN9-datasheet.pdf"
where = "page 2, table 'Display'"
confidence = "official"

[sources."capability[0].spec.palette"]
doc = "ACME-EPAPER-2IN9-datasheet.pdf"
where = "page 2, 'Colors: black / white'"
confidence = "official"

[sources."capability[0].spec.refresh"]
doc = "ACME-EPAPER-2IN9-datasheet.pdf"
where = "page 5, 'full refresh about 3 s'"
confidence = "official"

[sources."capability[0].spec.sleepy"]
doc = "https://example.com/wiki/acme-epaper-2in9"
where = "section 'Power': battery powered, deep sleep between updates"
confidence = "inferred"
note = "the wiki describes a battery board; deep sleep is assumed"

[sources."capability[1]"]
doc = "ACME-EPAPER-2IN9-schematic-v1.1.pdf"
where = "page 4, key BOOT"
confidence = "official"

[sources."capability[1].spec.label"]
doc = "ACME-EPAPER-2IN9-schematic-v1.1.pdf"
where = "page 4, key BOOT"
confidence = "official"

[[conflicts]]
field = "pins.epd.busy"
  [[conflicts.claims]]
  doc = "https://example.com/wiki/acme-epaper-2in9"
  where = "pin table"
  says = "GPIO13"
  [[conflicts.claims]]
  doc = "ACME-EPAPER-2IN9-schematic-v1.1.pdf"
  where = "page 3"
  says = "GPIO14"

[pins.epd]
mosi = 11
# busy is not written: the documents disagree, it is in todo

[[capability]]
id   = "screen"
kind = "display.scene"
  [capability.spec]
  width = 296
  height = 128
  palette = ["white", "black"]
  font_tiers = ["small", "medium", "large"]
  max_elements = 30
  max_mask_bytes = 4736
  refresh = "slow"
  sleepy = false

[[capability]]
id   = "boot"
kind = "input.button"
  [capability.spec]
  label = "BOOT"
'''

HARDWARE_PREFIXES = ("display.", "input.", "sense.", "actuator.", "audio.", "node.sleep", "sys.firmware", "sys.log")


def capability_kinds_text():
    """ref/capability-kinds.md: the hardware kinds a board may list, their spec fields and the words of the enums."""
    c = contract.load()
    lines = ["# Capability kinds you may use", "",
             "Only these kinds. Spec fields marked with ? may be left out; every other field of `display.scene` and `input.touch` is required.", ""]
    for kind, d in c["capabilities"].items():
        if not kind.startswith(HARDWARE_PREFIXES):
            continue
        spec = d.get("spec") or {}
        lines.append("- `%s`%s" % (kind, "  spec: " + ", ".join("%s (%s)" % (k, v) for k, v in spec.items()) if spec else "  (no spec fields)"))
    colors = sorted(k for k in (c.get("colors") or []) if "_" not in k and k not in ("key", "nav", "sub"))
    lines += ["", "Palette colour names: " + ", ".join(colors),
              "font_tiers values: " + ", ".join(c["enums"]["Tier"]), "refresh values: " + ", ".join(c["enums"]["Refresh"]), ""]
    return "\n".join(lines)
