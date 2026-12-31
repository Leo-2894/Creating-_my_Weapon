"""준비 화면을 크롬으로 본다: 사진을 지우는 동안 적은 글이 남는가(R1-2), 잘못 지워진 캐릭터를 원본으로 되돌리는가(R1-1). 배경 지우기는 가짜다."""
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import numpy as np
import uvicorn
from PIL import Image
from websockets.sync.client import connect

from ailive import cutout, files
from ailive.app import CONFIG, create
from ailive.astra import Astra
from ailive.fake import FakeVoice, fake_brain

from .test_app import KEY
from .test_avatar import FakeCodex, person
from .test_watch import CHROME

INFO = "도자기로 만들었다. 용량은 350ml이다. 손잡이가 넓어 네 손가락이 들어간다. "


class Page:
    """크롬의 탭 하나. 확인 창은 모두 거절한다."""

    def __init__(self, ws):
        self.ws, self.n, self.asked = ws, 0, []
        for name in ("Runtime", "Page", "DOM"):
            self.send(f"{name}.enable")

    def send(self, method, **params):
        self.n += 1
        me = self.n
        self.ws.send(json.dumps({"id": me, "method": method, "params": params}))
        while (m := json.loads(self.ws.recv(20))).get("id") != me:
            if m.get("method") == "Page.javascriptDialogOpening":
                self.asked.append(m["params"]["message"])
                self.n += 1
                self.ws.send(json.dumps({"id": self.n, "method": "Page.handleJavaScriptDialog", "params": {"accept": False}}))
        return m.get("result", {})

    def js(self, code):
        got = self.send("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True, userGesture=True)
        if "exceptionDetails" in got:
            raise AssertionError(got["exceptionDetails"]["exception"].get("description"))
        return got["result"].get("value")

    def until(self, code):
        for _ in range(200):
            if self.js(code):
                return
            time.sleep(0.05)
        raise AssertionError(f"기다리다 멈춤: {code}")

    def put(self, selector, *paths):
        root = self.send("DOM.getDocument")["root"]["nodeId"]
        self.send("DOM.setFileInputFiles", nodeId=self.send("DOM.querySelector", nodeId=root, selector=selector)["nodeId"], files=[str(p) for p in paths])


@unittest.skipUnless(CHROME, "크롬이 없다")
class Host(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.enterContext(mock.patch.object(files, "DATA", self.dir / "data"))
        self.go, real = threading.Event(), cutout.cutout  # go를 켜야 배경이 다 지워진다

        def slow(im):
            self.go.wait(30)
            return real(im, lambda rgb: np.pad(np.ones((512, 512)), 256))  # 가운데만 남긴다
        self.enterContext(mock.patch.object(cutout, "cutout", slow))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        astra = Astra(CONFIG, book=None, call=FakeCodex(logged_in=False))
        server = uvicorn.Server(uvicorn.Config(create(fake_brain, FakeVoice(), KEY["X-Host-Key"], usage=None, astra=astra), host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, server, "should_exit", True)
        self.addCleanup(self.go.set)
        chrome = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--remote-debugging-port=0", *([] if os.name == "nt" else ["--no-sandbox"]),
                                   f"--user-data-dir={self.dir / 'profile'}", "--window-size=1200,900", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(chrome.wait, 10)
        self.addCleanup(chrome.kill)
        told = self.dir / "profile" / "DevToolsActivePort"
        for _ in range(300):
            if server.started and told.exists() and "\n" in told.read_text():
                break
            time.sleep(0.1)
        tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{told.read_text().split()[0]}/json"))
        self.page = Page(self.enterContext(connect(next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page"), max_size=None)))
        self.page.send("Page.navigate", url=f"http://127.0.0.1:{port}/host#key={KEY['X-Host-Key']}")
        self.page.until("!!document.querySelector('#catalog figure') && !document.getElementById('app').hidden")
        self.photo = self.dir / "photo.png"
        Image.new("RGB", (400, 300), "orange").save(self.photo)

    def test_typing_goes_on_while_the_back_is_cut(self):
        page = self.page
        for where, start in (("#editing", "document.getElementById('newGood').click()"), ("#goods", "document.getElementById('cancelGood').click(); document.querySelector('#catalog figure button').click()")):
            with self.subTest(where=where):
                self.go.clear()
                page.js(start)
                area, shots = f"document.querySelector('{where} .good textarea')", f"document.querySelectorAll('{where} .good .photos img')"
                before = page.js(f"{shots}.length")
                page.put(f"{where} .good input[type=file]", self.photo)
                page.until(f"document.querySelector('{where} .good').textContent.includes('지우는 중')")
                page.js(f"window.was = {area}; was.value = ''; was.focus()")
                page.send("Input.insertText", text=INFO)
                page.send("Input.imeSetComposition", text="하", selectionStart=1, selectionEnd=1)  # 글자를 조합하는 도중에
                self.go.set()  # 사진이 다 지워진다
                page.until(f"{shots}.length === {before + 1}")
                self.assertEqual(INFO + "하", page.js(f"{area}.value"))
                page.send("Input.imeSetComposition", text="한", selectionStart=1, selectionEnd=1)
                page.send("Input.insertText", text="한")
                page.send("Input.insertText", text=" 손에 잡힌다.")
                self.assertEqual([INFO + "한 손에 잡힌다.", True], page.js(f"[{area}.value, document.activeElement === was && was.isConnected]"))
                self.assertIn("/cut-", page.js(f"[...{shots}].at(-1).src"))
        # 목록에서 다른 상품을 더해 칸이 새로 그려져도, 그 뒤에 지워진 사진이 보인다
        self.go.clear()
        page.put("#goods .good input[type=file]", self.photo)
        page.until("document.querySelector('#goods .good').textContent.includes('지우는 중')")
        page.js("document.querySelectorAll('#catalog figure')[1].querySelector('button').click()")
        self.assertIn("지우는 중", page.js("document.querySelector('#goods .good').textContent"))
        self.go.set()
        page.until("document.querySelectorAll('#goods .good:first-child .photos img').length === 3")
        self.assertNotIn("지우는 중", page.js("document.querySelector('#goods .good').textContent"))

    def test_wrongly_cut_character_can_go_back(self):
        page, file = self.page, self.dir / "character.png"
        flat = Image.new("RGB", (560, 1120), "white")
        flat.paste(person(), mask=person().getchannel("A"))
        flat.save(file)
        self.go.set()
        page.put("#charFile", file)
        page.until("!document.getElementById('charBack').hidden")
        look = "[document.querySelector('#preview .pose img').getAttribute('src'), document.getElementById('backSeen').getAttribute('src'), document.getElementById('backClear').ariaPressed, document.getElementById('backWhole').ariaPressed]"
        clear = page.js(look)
        self.assertEqual((clear[0], "true", "false"), tuple(clear[1:]))
        page.js("document.getElementById('backWhole').click()")
        page.until("document.getElementById('backWhole').ariaPressed === 'true'")
        page.until(f"document.querySelector('#preview .pose img').getAttribute('src') !== {json.dumps(clear[0])}")
        whole = page.js(look)
        self.assertEqual((whole[0], "false", "true"), tuple(whole[1:]))
        self.assertEqual(1, page.js("document.querySelectorAll('#savedOnes option[value^=\"/avatar/\"]').length"))  # 짝은 하나로 보인다
        page.js("document.getElementById('charInfo').textContent = ''")
        page.put("#charFile", file)  # 같은 파일을 다시 넣어도 고른 쪽이다
        page.until("document.getElementById('charInfo').textContent.includes('전에 넣은')")
        self.assertEqual(whole, page.js(look))
        page.js("document.getElementById('backClear').click()")
        page.until(f"document.querySelector('#preview .pose img').getAttribute('src') === {json.dumps(clear[0])}")
        self.assertEqual((clear, []), (page.js(look), page.asked))

    def test_only_the_goods_of_this_show_need_approval_again(self):
        """승인한 뒤 상품 목록의 창에 넣고 닫은 사진과 3D는, 처리가 끝나도 방송의 승인을 풀지 않는다(R2-1)."""
        page = self.page
        page.js("for (const n of [0, 1, 2]) document.querySelectorAll('#catalog figure')[n].querySelector('button').click(); document.getElementById('write').click()")
        page.until("document.querySelectorAll('.topic').length > 3 && document.getElementById('writing').textContent.includes('썼어요')")
        ready, yes, no = "[document.getElementById('start').disabled, document.getElementById('ready').textContent]", [False, "승인했습니다. 시작할 수 있어요."], [True, ""]

        def approve():
            page.js("document.getElementById('approve').click()")
            page.until("!document.getElementById('start').disabled")
            self.assertEqual(yes, page.js(ready))

        def put(where, kind, then=""):
            """파일을 넣고, 처리가 끝나기 전에 then을 한다. 3D는 망가진 파일이라 줄이지 못하고, 그대로 넣을지 묻는 창을 거절한다."""
            self.go.clear()
            asked, cuts = len(page.asked), "performance.getEntriesByType('resource').filter((x) => x.name.endsWith('/cutout')).length"
            before = page.js(cuts)
            made, name = ("await c.convertToBlob()", "a.png") if kind == "image" else ("'3D가 아님'", "a.glb")
            page.js(f"(async () => {{ const box = new DataTransfer(), at = document.querySelector('{where} .good input[accept*={kind}]'); const c = new OffscreenCanvas(60, 40); c.getContext('2d').fillRect(0, 0, 60, 40);"
                    f"box.items.add(new File([{made}], '{name}')); at.files = box.files; at.dispatchEvent(new Event('change')); {then} }})()")
            self.go.set()
            for _ in range(200):
                if len(page.asked) > asked if kind == "gltf" else page.js(cuts) > before:
                    break
                page.js("new Promise((ok) => setTimeout(ok, 50))")
            else:
                self.fail("처리가 끝나지 않음")
            page.js("new Promise((ok) => setTimeout(ok, 200))")

        approve()
        for start in ("document.getElementById('newGood').click()", "document.querySelectorAll('#catalog figure')[1].querySelector('.bar button').click()"):  # 새 상품 등록, 고치기
            for kind in ("image", "gltf"):
                with self.subTest(start=start, kind=kind):
                    page.js(start)
                    put("#editing", kind, "document.getElementById('cancelGood').click();")
                    got = page.js(ready)
                    if got != yes:
                        approve()
                    self.assertEqual(yes, got)
        for kind in ("image", "gltf"):  # 이번 방송의 상품에 넣으면 다시 승인해야 한다
            with self.subTest(kind=kind):
                put("#goods", kind)
                self.assertEqual(no, page.js(ready))
                approve()


if __name__ == "__main__":
    unittest.main()
