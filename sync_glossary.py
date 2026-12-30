import argparse
import json
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PRESETS_FILE = BASE_DIR / "glossaries" / "live_presets.json"
LEGACY_GLOSSARY_FILE = BASE_DIR / "glossaries" / "kamitsubaki.md"
SETTINGS_FILE = BASE_DIR / "user_settings.json"
EXAMPLE_SETTINGS_FILE = BASE_DIR / "user_settings.kamitsubaki.example.json"


def parse_asr_table(md_text: str) -> list[dict]:
    """Parse section 1 Markdown table from the single-source glossary."""
    m = re.search(r"##\s*1\..*?\n(.*?)(?:\n---|\n##\s*2\.|\Z)", md_text, re.DOTALL)
    if not m:
        return []
    rows = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line.startswith("|") or not line.endswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 4:
            continue
        if cells[0].startswith("---") or "常见 ASR" in cells[0]:
            continue
        rows.append(
            {
                "mishear": cells[0],
                "original": cells[1],
                "zh": cells[2],
                "note": cells[3],
            }
        )
    return rows


def verify_source_coverage(config: dict, asr_rows: list[dict]) -> list[str]:
    """Check that key canonical terms referenced by live_presets exist in the source table."""
    haystack = "\n".join(
        f"{r['mishear']} {r['original']} {r['zh']} {r['note']}" for r in asr_rows
    )
    missing = []
    for member, keys in config.get("asr_table_checks", {}).items():
        for kw in keys:
            if kw not in haystack:
                missing.append(f"{member}:{kw}")
    return missing


def compile_preset_prompt(config: dict, preset: dict) -> str:
    """Compile a compact LiveTranslate system_prompt for a single preset."""
    header = config["header"].rstrip()
    persona = preset.get("persona", "").strip()
    cast = preset.get("cast", [])
    is_all = preset.get("short") == "all"

    lines = [header]
    if persona:
        lines.append(persona)
    lines.append("Glossary (Kotoba同音还原):")
    if is_all:
        lines.append(f"- {config['shared_core_terms']}")
        for m in cast:
            block = config["member_glossary"].get(m, "").strip()
            if block:
                lines.append(f"- {block}")
        for extra in config.get("all_extra_glossary", []):
            lines.append(f"- {extra}")
    else:
        lines.append(f"- {config['shared_short_terms']}")
        for m in cast:
            block = config["member_glossary"].get(m, "").strip()
            if block:
                lines.append(f"- {block}")
    return "\n".join(lines).strip()


def resolve_preset(config: dict, cast_name: str) -> dict:
    needle = cast_name.strip().lower()
    for p in config["presets"]:
        if needle in (p["key"].lower(), p["short"].lower()):
            return p
    valid = ", ".join(p["short"] for p in config["presets"])
    raise ValueError(f"Unknown preset '{cast_name}'. Valid options: {valid}")


def update_legacy_glossary_md(all_prompt: str, source_path: str):
    if not LEGACY_GLOSSARY_FILE.exists():
        return
    md = LEGACY_GLOSSARY_FILE.read_text(encoding="utf-8")
    body = all_prompt.split("Glossary (Kotoba同音还原):", 1)
    glossary_block = (
        "Glossary (Kotoba同音还原):" + body[1] if len(body) > 1 else all_prompt
    )
    pattern = r"(<!--\s*GLOSSARY_PROMPT_START\s*-->)(.*?)(<!--\s*GLOSSARY_PROMPT_END\s*-->)"
    if re.search(pattern, md, re.DOTALL):
        md = re.sub(
            pattern,
            lambda m: f"{m.group(1)}\n{glossary_block}\n{m.group(3)}",
            md,
            count=1,
            flags=re.DOTALL,
        )
        LEGACY_GLOSSARY_FILE.write_text(md, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(
        description="Compile KAMITSUBAKI glossary & Live persona presets into LiveTranslate."
    )
    parser.add_argument(
        "--source",
        default=None,
        help="Path to single-source kamitsubaki.md (defaults to live_presets.json source_glossary).",
    )
    parser.add_argument(
        "--cast",
        default="all",
        help="Preset to sync into user_settings.json (all, kaf, rime, guirime, isekai, haru, koko).",
    )
    parser.add_argument(
        "--compile-only",
        action="store_true",
        help="Only compile snapshots into glossaries/live_presets.json without modifying user_settings.json.",
    )
    parser.add_argument(
        "--print-cast",
        default=None,
        help="Print compiled prompt for a preset and exit without writing files.",
    )
    args = parser.parse_args()

    config = json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
    source_path = Path(args.source or config.get("source_glossary", ""))
    source_used = "snapshot-only"
    if source_path and source_path.exists():
        md_text = source_path.read_text(encoding="utf-8")
        asr_rows = parse_asr_table(md_text)
        missing = verify_source_coverage(config, asr_rows)
        source_used = f"{source_path} ({len(asr_rows)} ASR rows)"
        if missing:
            print(f"[WARN] Keys not found in source ASR table: {', '.join(missing)}")
    else:
        print(f"[INFO] Source glossary not found at {source_path}; using local live_presets.json snapshot.")

    compiled_map = {}
    for p in config["presets"]:
        prompt = compile_preset_prompt(config, p)
        p["compiled_prompt"] = prompt
        compiled_map[p["key"]] = prompt

    if args.print_cast:
        p = resolve_preset(config, args.print_cast)
        text = compiled_map[p["key"]]
        print(f"=== {p['key']} ({len(text)} chars) ===")
        print(text)
        return

    PRESETS_FILE.write_text(
        json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    update_legacy_glossary_md(compiled_map["kamitsubaki_all"], str(source_path))

    print(f"Compiled {len(config['presets'])} presets from {source_used}:")
    for p in config["presets"]:
        print(f"  - {p['short']:8s} ({p['key']:20s}): {len(p['compiled_prompt']):4d} chars")

    if args.compile_only:
        return

    target = resolve_preset(config, args.cast)
    if SETTINGS_FILE.exists():
        settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    elif EXAMPLE_SETTINGS_FILE.exists():
        settings = json.loads(EXAMPLE_SETTINGS_FILE.read_text(encoding="utf-8"))
    else:
        settings = {}

    settings["prompt_preset"] = target["key"]
    settings["system_prompt"] = compiled_map[target["key"]]
    settings.setdefault("stream_topic", "")
    SETTINGS_FILE.write_text(
        json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(
        f"Synced preset '{target['key']}' ({len(settings['system_prompt'])} chars) into {SETTINGS_FILE}"
    )


if __name__ == "__main__":
    main()
