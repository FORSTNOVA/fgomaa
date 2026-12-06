import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from src.strategy.auto_party_assembler import AutoPartyAssembler
from src.strategy.laplace import LaplaceError


FACE_DIR = Path(__file__).resolve().parents[1] / "data/templates/faces"


class CostumePickerTests(unittest.TestCase):
    def test_missing_metadata_downloads_ascension_and_costume_faces(self):
        assembler = AutoPartyAssembler()
        metadata = {"extraAssets": {"faces": {
            "ascension": {"4": "https://static.atlasacademy.io/CN/Faces/f_1009300.png"},
            "costume": {"1": "https://static.atlasacademy.io/CN/Faces/f_1009400.png"},
        }}}
        assembler.faces_dir = FACE_DIR / "absent"
        with patch("src.strategy.auto_party_assembler.get_resource_path", return_value=assembler.faces_dir / "100900.json"), \
             patch("src.strategy.laplace.PublicData.get", return_value=metadata) as get, \
             patch("urllib.request.urlopen", side_effect=OSError("offline")) as fetch:
            assembler._get_servant_face_crops(100900)
        get.assert_called_once_with("CN", "servant", 100900)
        self.assertEqual([call.args[0].full_url.rsplit("/", 1)[1] for call in fetch.call_args_list],
                         [f"f_{i}.png" for i in (1009000, 1009001, 1009002, 1009003, 1009300, 1009400)])

    def test_offline_empty_crops_are_retried_with_known_costumes(self):
        assembler = AutoPartyAssembler()
        assembler.faces_dir = FACE_DIR / "absent"
        with patch("src.strategy.auto_party_assembler.get_resource_path", return_value=assembler.faces_dir / "100100.json"), \
             patch("src.strategy.laplace.PublicData.get", side_effect=LaplaceError("offline")), \
             patch("urllib.request.urlopen", side_effect=OSError("offline")) as fetch:
            self.assertEqual(assembler._get_servant_face_crops(100100), [])
            self.assertEqual([call.args[0].full_url.rsplit("/", 1)[1] for call in fetch.call_args_list],
                             [f"f_{i}.png" for i in (1001000, 1001001, 1001002, 1001003, 1001010, 1001020)])
            assembler.faces_dir = FACE_DIR
            self.assertTrue(assembler._get_servant_face_crops(100100))

    def test_slot_rotation_and_wrong_servant(self):
        assembler = AutoPartyAssembler()

        def upper(svt_id):
            with Image.open(FACE_DIR / f"f_{svt_id}0.png") as img:
                w, h = img.size
                return np.array(img.convert("RGB").crop((int(w * .22), int(h * .24), int(w * .86), int(h * .64))))

        portrait = upper(100900)
        h, w = portrait.shape[:2]
        for svt_id in (100900, 100100):
            assembler._template_cache[svt_id] = [cv2.cvtColor(upper(svt_id), cv2.COLOR_RGB2BGR)]
        for angle in (0, -8, -12):
            with self.subTest(angle=angle):
                matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1)
                tilted = cv2.warpAffine(portrait, matrix, (w, h), borderMode=cv2.BORDER_REPLICATE)
                card = cv2.resize(tilted, (int(w * 2.1), int(h * 2.1)))
                stage = Image.new("RGB", (1920, 1080))
                stage.paste(Image.fromarray(card), (375, 230))
                with patch.object(assembler, "_rotate_template", wraps=assembler._rotate_template) as rotate:
                    matched, score = assembler.verify_slot_has_servant(stage, 2, 100900)
                    self.assertTrue(matched)
                    self.assertGreater(score, .99)
                    if angle == 0:
                        rotate.assert_not_called()
                    else:
                        self.assertTrue(rotate.called)
                self.assertFalse(assembler.verify_slot_has_servant(stage, 2, 100100)[0])

    def test_cached_public_costume_matches_real_filtered_picker(self):
        image = Image.open(Path(__file__).parent / "fixtures/nitocris_costume_picker.png")
        assembler = AutoPartyAssembler()
        matched, score, point = assembler.match_servant_in_region(
            image, 501200, roi=(140, 275, 1800, 1065),
            scales=[1.65, 1.75, 1.85, 1.95, 2.05],
        )
        self.assertTrue(matched)
        self.assertGreater(score, 0.8)
        self.assertTrue(1270 < point[0] < 1520 and 590 < point[1] < 870)


if __name__ == "__main__":
    unittest.main()
