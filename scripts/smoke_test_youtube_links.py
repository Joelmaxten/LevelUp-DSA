"""
Smoke test for the YouTube link host: every video link we WRITE uses https://www.youtube.com/watch?v=ID (the bare host
youtube.com does not open on some networks), the resolver still READS every form it always did, and the roadmap page
opens a video at www.youtube.com even when a roadmap saved earlier still holds the bare host.

NO EXTERNAL CALLS, no database, no API key: the YouTube client is a small fake, the knowledge-base index is a dict.
The JavaScript helper is also run for real with Node when Node is installed (otherwise that part is reported as skipped,
not as passed).

Usage:
    PYTHONPATH=. python scripts/smoke_test_youtube_links.py

Exits non-zero if any check fails.
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()   # before any app import: the config reads the environment when it is imported

from app.pipeline import youtube_resources as yr

checks = []
skipped = []


def check(description, condition):
    checks.append((description, bool(condition)))
    print(f"[{'PASS' if condition else 'FAIL'}] {description}")


ID = "dQw4w9WgXcQ"
ID2 = "9bZkp7q19f0"
ID3 = "kJQP7kiw5Fk"
WWW = "https://www.youtube.com/watch?v="


class FakeSearch:
    """A stand-in for youtube_client.search().list(...).execute() with canned items."""
    def __init__(self, items):
        self.items = items

    def list(self, **_kwargs):
        return self

    def execute(self):
        return {"items": self.items}


class FakeClient:
    def __init__(self, items):
        self._search = FakeSearch(items)

    def search(self):
        return self._search


def item(video_id, title="A video"):
    return {"id": {"videoId": video_id}, "snippet": {"title": title}}


# ---------------------------------------------------------------- the resolver (Python)
def test_resolver():
    check("watch_url builds https://www.youtube.com/watch?v=ID", yr.watch_url(ID) == WWW + ID)
    check("watch_url output round-trips through video_id_from_url", yr.video_id_from_url(yr.watch_url(ID)) == ID)

    # video_id_from_url is unchanged: it reads the same forms as before (m.youtube.com is NOT one of them: a separate follow-up)
    accepted = [f"https://youtube.com/watch?v={ID}", f"https://www.youtube.com/watch?v={ID}", f"https://youtu.be/{ID}",
                f"https://youtube.com/embed/{ID}", f"https://www.youtube.com/embed/{ID}"]
    check("video_id_from_url still accepts bare, www, youtu.be and embed links (all five forms give the id)",
          all(yr.video_id_from_url(u) == ID for u in accepted))
    rejected = [f"http://www.youtube.com/watch?v={ID}", f"https://m.youtube.com/watch?v={ID}", "https://www.youtube.com/watch?v=short",
                "https://www.youtube.com/playlist?list=PL123", "https://example.com/watch?v=" + ID, "not a url", None, 42]
    check("video_id_from_url still rejects http, m.youtube.com (unchanged), bad ids, playlists, other hosts and non-strings",
          all(yr.video_id_from_url(u) is None for u in rejected))

    # resolve_step_from_kb: KB links in every host form come out as the www form, keeping the id
    node_index = {
        "n1": {"title": "Topic one", "resources": [
            {"type": "video", "title": "Bare host", "url": f"https://youtube.com/watch?v={ID}"},
            {"type": "video", "title": "www host", "url": f"https://www.youtube.com/watch?v={ID2}"}]},
        "n2": {"title": "Topic two", "resources": [
            {"type": "video", "title": "Short link", "url": f"https://youtu.be/{ID3}"},
            {"type": "video", "title": "Not a video link", "url": "https://www.youtube.com/playlist?list=PL1"}]},
    }
    videos, _resources, drops, _origin = yr.resolve_step_from_kb({"title": "A step", "topic_refs": ["n1", "n2"]}, node_index)
    check("resolve_step_from_kb: every selected video url starts with https://www.youtube.com/watch?v=",
          videos and all(v["url"].startswith(WWW) for v in videos))
    check("resolve_step_from_kb: the ids are kept (bare, www and youtu.be inputs all resolved) and video_id matches the url",
          {v["video_id"] for v in videos} == {ID, ID2, ID3} and all(v["url"] == WWW + v["video_id"] for v in videos))
    check("resolve_step_from_kb: other fields are untouched (title, source, topic) and the playlist link is still dropped as before",
          {v["title"] for v in videos} == {"Bare host", "www host", "Short link"} and all(v["source"] == "roadmap.sh" for v in videos)
          and drops["playlist_link"] == 1)

    # fetch_video_for_step (the old-roadmap / no-topic_refs path)
    found = yr.fetch_video_for_step("Some step", youtube_client=FakeClient([item(ID, "Top result")]))
    check("fetch_video_for_step: the url is the www form and the title is kept",
          found == {"title": "Top result", "url": WWW + ID})
    check("fetch_video_for_step: still returns None when the search finds nothing",
          yr.fetch_video_for_step("Some step", youtube_client=FakeClient([])) is None)

    # _fallback_search_videos
    extra = yr._fallback_search_videos("Step", "Phase", FakeClient([item(ID), item(ID2), item("bad")]), exclude_ids={ID}, needed=3)
    check("_fallback_search_videos: urls are the www form; an excluded id and a badly shaped id are still skipped",
          [v["video_id"] for v in extra] == [ID2] and extra[0]["url"] == WWW + ID2 and extra[0]["source"] == "youtube_search")

    # nothing under app/ writes the bare host any more
    offenders = []
    for path in list(Path("app").rglob("*.py")) + list(Path("app").rglob("*.js")) + list(Path("app").rglob("*.html")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.search(r"https://youtube\.com/watch", text):
            offenders.append(str(path))
    check("no file under app/ builds a bare-host link (https://youtube.com/watch...)", offenders == [])

    # a whole roadmap through the real entry point, KB-only (no network): every video and the legacy resource are www
    chunks = [{"node_id": nid, **meta} for nid, meta in node_index.items()]
    roadmap = {"phases": [{"phase_number": 1, "title": "Phase", "steps": [{"title": "A step", "topic_refs": ["n1", "n2"]}]}]}
    enriched, _stats = yr.fetch_resources_for_roadmap(roadmap, chunks=chunks, use_youtube=False)
    step = enriched["phases"][0]["steps"][0]
    check("fetch_resources_for_roadmap (KB only): every videos[].url and the legacy resource.url are the www form",
          step["videos"] and all(v["url"].startswith(WWW) for v in step["videos"]) and step["resource"]["url"].startswith(WWW))


# ---------------------------------------------------------------- the roadmap page (JavaScript)
def js_source():
    return Path("app/static/js/results.js").read_text(encoding="utf-8")


def function_source(text, name):
    """The source of `function name(...) { ... }`, found by counting braces from its first '{'."""
    start = text.index(f"function {name}(")
    depth, i = 0, text.index("{", start)
    for j in range(i, len(text)):
        depth += text[j] == "{"
        depth -= text[j] == "}"
        if depth == 0:
            return text[start:j + 1]
    raise ValueError(f"unbalanced braces in {name}")


def test_page_source():
    js = js_source()
    check("results.js defines the videoHref helper", "function videoHref(" in js)
    row = function_source(js, "videoRow")
    check("videoRow builds its href with videoHref(video.url), not the stored url as-is",
          "href: videoHref(video.url)" in row and "href: video.url" not in row)
    check("videoRow still links only when isSafeUrl(video.url) (https-only check kept); the legacy step.resource goes through videoRow",
          "if (isSafeUrl(video.url))" in row and "videoRow(step.resource)" in js)
    check("isSafeUrl is unchanged: a string that starts with https://",
          re.search(r'function isSafeUrl\(url\) \{\s*return typeof url === "string" && /\^https:\\/\\//i\.test\(url\);\s*\}', js) is not None)
    check("the stale comment ('always https://youtube.com/...') is gone and the www form is named instead",
          "always https://youtube.com" not in js and "https://www.youtube.com/watch?v=ID" in js)
    helper = function_source(js, "videoHref")
    check("videoHref rewrites only the exact host youtube.com, inside a try/catch, and returns the url otherwise",
          'parsed.hostname === "youtube.com"' in helper and "try {" in helper and "catch" in helper and helper.rstrip().endswith("return url;\n}")
          and "startsWith" not in helper and "includes(" not in helper)
    check("videoHref does not touch the scheme or the isSafeUrl decision (no 'protocol' or 'https' handling inside it)",
          "protocol" not in helper and "https" not in helper)


def test_page_helper_runs():
    node = shutil.which("node")
    if not node:
        skipped.append("the JavaScript helper was not run: Node is not installed (source checks above still ran)")
        print("[SKIP] run videoHref with Node: Node is not installed")
        return
    helper = function_source(js_source(), "videoHref")
    cases = [
        (f"https://youtube.com/watch?v={ID}", f"https://www.youtube.com/watch?v={ID}", "bare host -> www, path and query kept"),
        (f"https://youtube.com/watch?v={ID}&t=30s", f"https://www.youtube.com/watch?v={ID}&t=30s", "extra query parameters kept"),
        (f"https://YouTube.com/watch?v={ID}", f"https://www.youtube.com/watch?v={ID}", "host case does not matter"),
        (f"https://www.youtube.com/watch?v={ID}", f"https://www.youtube.com/watch?v={ID}", "www host left alone"),
        (f"https://youtu.be/{ID}", f"https://youtu.be/{ID}", "youtu.be left alone"),
        (f"https://m.youtube.com/watch?v={ID}", f"https://m.youtube.com/watch?v={ID}", "m.youtube.com left alone"),
        ("https://example.com/watch?v=1", "https://example.com/watch?v=1", "another site left alone"),
        ("https://youtube.com.evil.example/watch?v=1", "https://youtube.com.evil.example/watch?v=1", "lookalike host left alone"),
        ("https://notyoutube.com/watch?v=1", "https://notyoutube.com/watch?v=1", "host that merely contains youtube.com left alone"),
        ("https://example.com/youtube.com/watch", "https://example.com/youtube.com/watch", "youtube.com only in the path left alone"),
        ("not a url", "not a url", "unparsable text returned unchanged"),
        ("", "", "empty string returned unchanged"),
    ]
    script = helper + "\nconst cases = " + repr([[c[0], c[1]] for c in cases]).replace("'", '"') + \
        ";\nlet bad = [];\nfor (const [input, want] of cases) { const got = videoHref(input); if (got !== want) bad.push([input, want, got]); }\n" \
        "if (videoHref(undefined) !== undefined || videoHref(null) !== null) bad.push(['non-string', 'unchanged', 'changed']);\n" \
        "console.log(JSON.stringify(bad));\n"
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    check("Node runs videoHref over 12 cases plus undefined/null: bare host becomes www, everything else comes back unchanged",
          result.returncode == 0 and result.stdout.strip() == "[]")
    if result.stdout.strip() != "[]":
        print("   details:", result.stdout.strip()[:400], result.stderr.strip()[:200])


def main():
    test_resolver()
    test_page_source()
    test_page_helper_runs()
    failed = [d for d, ok in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed" + (f" ({len(skipped)} skipped)" if skipped else ""))
    for note in skipped:
        print(f"SKIPPED: {note}")
    for d in failed:
        print(f"FAILED: {d}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
