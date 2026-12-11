"""Две раздельные области: изменения ради ref2v не должны менять код обычных заданий (правило владельца).
Здесь записаны SHA-256 их файлов в том виде, в каком они на ветке feature/single-part.
Запуск из корня репозитория:  python tests/test_story_frozen.py
Менять эти значения можно только вместе с намеренным изменением обычных заданий, которое одобрил владелец."""
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORY = {
    "worker/__init__.py": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "worker/pipeline.py": "ba8e3080aca2efe746068762c8bca3ac2ce1fa63aaa412b7524a1ffe94a6dc40",
    "worker/media.py": "3ff55c3950b116d957c576db74e354d6a3f4db2bf0c369f0ec3537197a660a3f",
    "worker/workflows.py": "fa3d7d62bde2be3c5a594a5416c1ce959ef027d6d595d7a2504389ddb3bcbaa5",
    "worker/comfy.py": "ce700c6f8ce36439343073a8f857f2eef67817f064b7669c1fdceb557e781aa4",
    "worker/checks.py": "3303f15ea54b4bbd45021347cb5caaae53178e3301bc6acbabb78684ec9fa131",
    "worker/storage.py": "2e7d343e2bc9b99a572e7eaef7c15dfac4a2ae23ea80fdeba668bed9b1446a71",
    "worker/requirements.txt": "65767ebad7c329812c5b48bd7f9d7639585b31d3235d6fca2a29f799df5c2ea0",
    "worker/config.py": "3990fa832daedd66d16e4dde5016c4d985033c927b0ec5d0058548960686c6c3",
    "workflows/fasth3.json": "de1fe5b1cc0a643f313a766c046e53f5168ad33c1d6fc8895f507d1f4badce49",
    "tests/test_e2e.py": "ae13cd1fe2d583c889994caee51075c52ab3063d0af6801fcb6a9620816cb655",
    "Dockerfile": "d54c55dc9bd01ab192674bc45d5d2deb6cf9b706e2d3ed93d9e58ce71d76c171",
    "docker/entrypoint.sh": "92a177c9fe998af98ed60202147fc9330fd1d38d50449f5e0c18a41a5d5e65cf",
}


def digest(path: str) -> str:
    text = (ROOT / path).read_bytes().decode("utf-8").replace("\r\n", "\n")
    if path == "worker/config.py":  # единственное, что здесь принадлежит ref2v или меняется с каждым образом
        text = "".join(l for l in text.splitlines(True) if not l.startswith(("WORKER_VERSION", "REF2V_")))
    return hashlib.sha256(text.encode()).hexdigest()


def main():
    changed = [p for p, want in STORY.items() if not (ROOT / p).is_file() or digest(p) != want]
    for p in STORY:
        print(("  FAIL " if p in changed else "  OK   ") + p)
    if changed:
        raise SystemExit(f"изменён код обычных заданий: {', '.join(changed)}")
    print("\nКОД ОБЫЧНЫХ ЗАДАНИЙ — КАК НА feature/single-part")


if __name__ == "__main__":
    main()
