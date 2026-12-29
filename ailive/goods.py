"""상품 목록(LC-104). 처음에는 시연용 10개이고, 고친 목록은 자료 폴더에 남는다. 방송은 고른 상품의 사본을 쓴다."""
import json
import uuid
from pathlib import Path

from . import files

FIRST = Path(__file__).parent / "goods.json"


class Goods:
    def __init__(self, folder=None):
        self.path = (folder or files.DATA) / "goods.json"

    def all(self):
        return json.loads((self.path if self.path.exists() else FIRST).read_text("utf-8"))

    def _keep(self, items):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = self.path.with_suffix(".new")
        new.write_text(json.dumps(items, ensure_ascii=False, indent=1), "utf-8")
        new.replace(self.path)

    def add(self, item):
        made = {"id": uuid.uuid4().hex[:8], "demo": False, **item}
        self._keep([made, *self.all()])
        return made["id"]

    def change(self, gid, item):
        items = self.all()
        next(g for g in items if g["id"] == gid).update(item)
        self._keep(items)

    def drop(self, gid):
        self._keep([g for g in self.all() if g["id"] != gid])

    def files(self):
        """목록이 쓰는 올린 파일의 이름. 방송을 지울 때 남긴다."""
        return {u.rsplit("/", 1)[1] for g in self.all() for u in (*g["photos"], g["model"]) if u}
