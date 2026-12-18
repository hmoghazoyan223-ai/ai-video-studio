"""Две раздельные области: изменения ради ref2v не должны менять код обычных заданий (правило владельца).
Здесь записаны SHA-256 их файлов в том виде, в каком они на ветке feature/single-part.
Запуск из корня репозитория:  python tests/test_story_frozen.py
Менять эти значения можно только вместе с намеренным изменением обычных заданий, которое одобрил владелец."""
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORY = {
    "worker/__init__.py": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "worker/pipeline.py": "df709b7cb674ca5eb4dc1dd50a0971e9211ea30d796265bffb896a883e243118",
    "worker/media.py": "3ff55c3950b116d957c576db74e354d6a3f4db2bf0c369f0ec3537197a660a3f",
    "worker/workflows.py": "468c30c83346d943bc58334a70d7564687182d7dfd5942eb0a78e4a40c77a066",
    "worker/comfy.py": "bfad13e5c0500ee0c586038cc5f43499eab11b62be78026f9ecc53376b75051c",
    "worker/checks.py": "3303f15ea54b4bbd45021347cb5caaae53178e3301bc6acbabb78684ec9fa131",
    "worker/storage.py": "2e7d343e2bc9b99a572e7eaef7c15dfac4a2ae23ea80fdeba668bed9b1446a71",
    "worker/requirements.txt": "65767ebad7c329812c5b48bd7f9d7639585b31d3235d6fca2a29f799df5c2ea0",
    "worker/config.py": "b2f43311ce2c34357113b020191d842353a5272049daae0fdfe93ee5a738786f",
    "workflows/fasth3.json": "de1fe5b1cc0a643f313a766c046e53f5168ad33c1d6fc8895f507d1f4badce49",
    "workflows/h3_i2v.json": "00e7472f52f231cb66d09b70653d8a3e707a70a8598084d76ff472acbe3c5c62",  # V45 (17 Dec 2026): полная H3, одобрено владельцем
    "workflows/h3_t2v.json": "1f327325c3ee8174b9b2ea54ff818c8be4ed0f4d833fc82673d96e474ee5f2c3",  # V62 (19 Dec 2026): текст→видео без картинки, одобрено владельцем
    "tests/test_e2e.py": "261d356e76c35791fe30736bb4954d9aed034aba0bba50a22f22e7c58fa76c63",
    "Dockerfile": "887e24e573982ec55721ae1a1d6241b45423b80c638be00be6e03e2b15d4d1c1",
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
