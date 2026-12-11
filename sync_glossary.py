import json
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
GLOSSARY_FILE = BASE_DIR / "glossaries" / "kamitsubaki.md"
SETTINGS_FILE = BASE_DIR / "user_settings.json"
EXAMPLE_SETTINGS_FILE = BASE_DIR / "user_settings.kamitsubaki.example.json"

PROMPT_HEADER = (
    "Translate {source_lang} VTuber livestream speech to Simplified {target_lang} (简体中文).\n"
    "Output ONLY one concise, natural colloquial Chinese subtitle. No notes, no alternatives.\n"
    "注意：输入来自实时日语语音识别（Kotoba-Whisper），可能存在同音错字、片假名外来语变形或 p/f/h 清浊音混淆"
    "（如 石井上町→ヰ世界情緒、純シン/順身→純真、ポロ→フォロー、アンピース→ONE PIECE、りめ/はる/ここ/かふ 为人名）。\n"
    "当字面不通或涉及神椿/Vsinger 直播、SNS、舞台音乐语境时，请优先结合对话历史按日语读音还原原意后再自然意译；"
    "若按读音仍无法确定对应专名，请直接音译或保留原文，切勿替换为读音无关的其他专名；"
    "字面通顺的日常口语则贴合原意直译，勿过度脑补。\n"
)


def main():
    md_text = GLOSSARY_FILE.read_text(encoding="utf-8")
    m = re.search(
        r"<!--\s*GLOSSARY_PROMPT_START\s*-->(.*?)<!--\s*GLOSSARY_PROMPT_END\s*-->",
        md_text,
        re.DOTALL,
    )
    if not m:
        raise RuntimeError("Missing GLOSSARY_PROMPT_START / GLOSSARY_PROMPT_END markers")
    glossary_block = m.group(1).strip()

    if SETTINGS_FILE.exists():
        settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    elif EXAMPLE_SETTINGS_FILE.exists():
        settings = json.loads(EXAMPLE_SETTINGS_FILE.read_text(encoding="utf-8"))
    else:
        settings = {}
    settings["system_prompt"] = PROMPT_HEADER + glossary_block
    SETTINGS_FILE.write_text(
        json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Synced enhanced glossary ({len(glossary_block)} chars, total prompt {len(settings['system_prompt'])} chars) into {SETTINGS_FILE}")


if __name__ == "__main__":
    main()
