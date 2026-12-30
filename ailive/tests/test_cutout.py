"""배경 지우기(LC-130)와 방송 배경 그림(LC-129). 모델은 가짜다."""
import json
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw

from ailive import cutout

ART = Path(cutout.__file__).parent / "art"
BLUE, WHITE = (40, 80, 200), (250, 250, 250)


def photo():
    """흰 배경에 파란 네모. 가장자리 한 줄은 반씩 섞였다."""
    im = Image.new("RGB", (400, 300), WHITE)
    d = ImageDraw.Draw(im)
    d.rectangle((99, 79, 300, 220), fill=tuple((a + b) // 2 for a, b in zip(BLUE, WHITE, strict=True)))
    d.rectangle((100, 80, 299, 219), fill=BLUE)
    return im


def seen(rgb):
    """가짜 모델: 흰 배경에서 먼 만큼 상품이다."""
    return np.clip((250 / 255 - rgb[..., 0]) / (210 / 255), 0, 1)


class Cutout(unittest.TestCase):
    def test_only_the_back_is_gone(self):
        out, why = cutout.cutout(photo(), seen)
        a = np.asarray(out)
        self.assertEqual(("", (400, 300), "RGBA"), (why, out.size, out.mode))
        self.assertEqual(0, a[:70, :, 3].max())
        self.assertTrue((a[84:216, 104:296] == (*BLUE, 255)).all())  # 안쪽의 색과 모양은 그대로다

    def test_no_white_edge(self):
        """어두운 배경에 올려도 가장자리에 흰 줄이 없다."""
        a = np.asarray(cutout.cutout(photo(), seen)[0]).astype(int)
        edge = a[(a[..., 3] > 60) & (a[..., 3] < 250)]
        self.assertGreater(len(edge), 100)
        self.assertLess(edge[:, 0].mean(), 100)  # 고치기 전에는 섞인 색 145쯤이다

    def test_transparent_is_left_alone(self):
        im = photo().convert("RGBA")
        im.paste((0, 0, 0, 0), (0, 0, 400, 60))
        out, why = cutout.cutout(im, mock.Mock(side_effect=AssertionError))
        self.assertEqual((im.tobytes(), ""), (out.tobytes(), why))
        out, _ = cutout.cutout(photo().convert("RGBA"), seen)  # 투명한 곳이 없는 PNG는 지운다
        self.assertEqual(0, np.asarray(out)[0, 0, 3])

    def test_original_when_it_goes_wrong(self):
        for value, word in ((0, "지워져요"), (1, "남아요"), (np.nan, "원본")):
            out, why = cutout.cutout(photo(), lambda rgb, v=value: np.full(rgb.shape[:2], v))
            self.assertIsNone(out)
            self.assertIn(word, why)

        def broken(rgb):
            raise MemoryError
        with self.assertLogs("ailive"):
            self.assertIn("원본", cutout.cutout(photo(), broken)[1])
        with mock.patch.object(cutout, "MODEL", Path("없음.onnx")), self.assertLogs("ailive"):
            self.assertEqual((None, "배경 지우기 모델이 없어요. 원본 사진을 씁니다."), cutout.cutout(photo()))


class Art(unittest.TestCase):
    def test_every_demo_photo_has_a_clear_one(self):
        goods = json.loads((ART.parent / "goods.json").read_text("utf-8"))
        names = [Path(p).name for g in goods for p in g["photos"]] + ["mug.webp"]
        self.assertEqual(11, len(names))
        for name in names:
            old, new = Image.open(ART / name).convert("RGB"), Image.open(ART / f"cut-{name}")
            self.assertEqual((old.size, "RGBA"), (new.size, new.mode), name)
            a, b = np.asarray(new).astype(int), np.asarray(old).astype(int)
            self.assertEqual(0, max(a[y, x, 3] for y in (0, -1) for x in (0, -1)), name)
            inside = a[..., 3] > 250
            self.assertTrue(cutout.LEAST < inside.mean() < cutout.MOST, name)
            self.assertLess(np.abs(a[..., :3] - b)[inside].mean(), 3, name)  # 색이 바뀌지 않았다(저장할 때 생기는 차이만)

    def test_stages(self):
        for name in ("studio", "living", "kitchen", "evening"):
            path = ART / f"stage-{name}.webp"
            with Image.open(path) as im:
                self.assertEqual((1536, 1024), im.size)
            self.assertLess(path.stat().st_size, 200_000)
