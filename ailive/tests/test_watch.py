"""시청 화면의 배치: 상품과 캐릭터의 그림이 안내 글, 자막, 버튼을 덮지 않는다. 크롬으로 실제 배치를 본다."""
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

WEB = Path(__file__).parent.parent / "web"
CHROME = shutil.which("google-chrome") or shutil.which("chrome") or next((str(p) for p in [Path("C:/Program Files/Google/Chrome/Application/chrome.exe")] if p.is_file()), None)
SIZES = ((1600, 900), (1024, 768), (390, 844))
LOOK = """
const wait = (f) => new Promise((ok) => { f.onload = ok; });
addEventListener('load', async () => {
  const out = [];
  for (const [w, h] of SIZES) {
    const f = document.createElement('iframe');
    f.style.cssText = `width:${w}px;height:${h}px;border:0`;
    f.srcdoc = PAGE;
    const ready = wait(f);
    document.body.replaceChildren(f);
    await ready;
    const d = f.contentDocument, $ = (id) => d.getElementById(id);
    // 화면을 꽉 채우는 상품 사진과, 화면 코드가 만드는 것과 같은 자세 그림(움직이기 전이라 transform이 없다)
    $('photo').src = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="900"><rect width="1200" height="900"/></svg>');
    await $('photo').decode();
    $('character').innerHTML = `<div class="flat"><div class="body many"><div class="pose" style="z-index:1"><img src="${$('photo').src}"><canvas></canvas></div></div></div>`;
    await d.querySelector('.pose img').decode();
    $('caption').textContent = '자막이 두 줄이 될 만큼 긴 말을 합니다. '.repeat(3);
    $('askedWho').textContent = '손님'; $('askedText').textContent = '질문입니다. '.repeat(9); $('toast').textContent = '세 개 팔렸어요';
    for (const id of ['cover', 'enter', 'caption', 'asked', 'toast']) {
      for (const x of ['cover', 'caption', 'asked', 'toast']) $(x).hidden = !(x === id || (id === 'enter' && x === 'cover'));
      const e = $(id), r = e.getBoundingClientRect();
      let under = 0, all = 0;
      for (let i = 0.5; i < 20; i++) for (let j = 0.5; j < 20; j++) {
        const x = r.left + (r.width * i) / 20, y = r.top + (r.height * j) / 20, top = d.elementFromPoint(x, y);
        if (!top || Math.hypot(i - 10, j - 10) > 10) continue; // 둥근 모서리는 그 요소가 아니므로 안에 드는 타원만 본다
        all++;
        if (!e.contains(top)) under++;
      }
      out.push([w, id, all, under]);
    }
  }
  document.body.textContent = 'RESULT' + JSON.stringify(out) + 'END';
});
"""


@unittest.skipUnless(CHROME, "크롬이 없다")
class Watch(unittest.TestCase):
    def test_nothing_covers_the_words_and_buttons(self):
        css = "".join(f"<style>{(WEB / n).read_text('utf-8')}</style>" for n in ("base.css", "watch.css"))
        page = re.sub(r"<script.*?</script>|<link[^>]*>", "", (WEB / "watch.html").read_text("utf-8"), flags=re.S).replace("<body>", css + "<body>")
        script = f"const SIZES = {json.dumps(SIZES)}, PAGE = {json.dumps(page).replace('</', '<' + chr(92) + '/')};{LOOK}"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            at = Path(d) / "look.html"
            at.write_text(f"<!doctype html><meta charset=utf-8><body><script>{script}</script>", "utf-8")
            out = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", *([] if os.name == "nt" else ["--no-sandbox"]), f"--user-data-dir={d}/profile", "--window-size=1700,1000",
                                  "--virtual-time-budget=5000", "--dump-dom", at.as_uri()], capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
        found = re.search(r"RESULT(\[.*?\])END", out[out.rfind("</script>"):] if "</script>" in out else out)
        self.assertTrue(found, out[-500:])
        rows = json.loads(html.unescape(found[1]))
        self.assertEqual(len(SIZES) * 5, len(rows))
        for width, name, seen, under in rows:
            with self.subTest(width=width, name=name):
                self.assertGreater(seen, 100)
                self.assertEqual(0, under)


if __name__ == "__main__":
    unittest.main()
