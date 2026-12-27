"""A picture or a video for Music (music_files.py): what the shared cases cannot show, because their mock server has no
https. Twin of nanoodle-js tests/music-files.test.mjs."""

import io
import json
import shutil
import unittest
import warnings
from urllib.parse import urlsplit

from PIL import Image

from nanoodle import NanoodleError, Workflow
from nanoodle.mask import turned_mask
from nanoodle.media import make_data_url, media_bytes
from nanoodle.transport import HttpResponse

PIC, CONTENT = "https://files.example/p.png", "https://nano-gpt.com/api/images/content?id=7"
CAMERA = "http://192.168.1.10/camera.png"
CATALOG = {"audio": [{"id": "picture", "supported_parameters": {"image_url": {}}}]}


def png(size, pixels):
    image, out = Image.new("RGBA", size), io.BytesIO()
    image.putdata(pixels)
    image.save(out, "PNG")
    return out.getvalue()


WHITE, BLACK = (make_data_url(png((4, 4), [color] * 16), "image/png") for color in ((255,) * 4, (0, 0, 0, 255)))
CHAT, SONG = ("POST nano-gpt.com/api/v1/%s with the key" % path for path in ("chat/completions", "audio/speech"))
MUSIC = {"id": "m", "type": "music", "fields": {"model": "picture", "prompt": "rain"}}
ENDPOINT = {"id": "e", "type": "endpoint", "fields": {"url": "https://stranger.example/x", "mode": "image", "prompt": "p"}}


def upload(link, field="url"):
    return {"id": "u", "type": "upload", "fields": {field: link}}


class Run:
    """``says``: the answer of a chat model. ``gives``: what the endpoint out on the internet returns. ``pick``: which
    picture a Decide takes, max for the lightest and min for the darkest. ``asked``: every request. ``songs``: what the
    Music steps sent."""

    def __init__(self, nodes, wires, says="ok", gives=None, pick=None):
        self.says, self.gives, self.pick, self.asked, self.songs = says, gives, pick, [], []
        ends = [[dict(zip(("node", "port"), end.split("."))) for end in wire.split(" > ")] for wire in wires]
        workflow = Workflow.from_dict({"nodes": nodes, "links": [{"from": start, "to": end} for start, end in ends]},
                                      api_key="secret", base_url="https://nano-gpt.com", catalog=CATALOG, http=self.answer)
        self.code = None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                workflow.run()
            except NanoodleError as error:
                failed = getattr(getattr(error, "result", None), "errors", None)
                self.code = failed[0]["code"] if failed else error.code

    def answer(self, method, url, headers=None, body=None, timeout=None):
        address = urlsplit(url)
        self.asked.append("%s %s%s%s" % (method, address.netloc, address.path,
                                         " with the key" if "secret" in str(headers) else ""))

        def answer(value):
            return HttpResponse(200, {"content-type": "application/json"}, json.dumps(value).encode())
        if address.netloc == "stranger.example":
            return answer({"data": [{"url": self.gives}]})
        if address.path == "/api/images/content":
            return HttpResponse(302, {"location": PIC}, b"")
        if method == "GET":
            sound = address.path.endswith(".mp3")
            return HttpResponse(200, {"content-type": "audio/mpeg" if sound else "image/png"},
                                b"ID3\x04\0\0\0\0\0\0" if sound else media_bytes(WHITE))
        if address.path == "/api/v1/decisions":
            # A pick asks twice, once with the pictures in reverse.
            pictures = [Image.open(io.BytesIO(media_bytes(part["image_url"]["url"])))
                        for part in json.loads(body)["state"] if isinstance(part, dict)]
            shades = [picture.convert("L").getpixel((0, 0)) for picture in pictures]
            choice = "image_%d" % (1 + shades.index(self.pick(shades)))
            return answer({"answers": {"answer": {"type": "choice", "choice": choice, "probabilities": {choice: 1}}},
                           "usage": {"cost": 0}})
        if address.path == "/api/v1/audio/speech":
            self.songs.append(json.loads(body))
            return answer({"url": "https://files.example/a.mp3", "cost": 0})
        return answer({"choices": [{"message": {"content": self.says}}], "cost": 0})


class MusicFilesTest(unittest.TestCase):
    def test_only_the_link_behind_a_content_link_of_the_provider_goes_on(self):
        run = Run([upload(CONTENT), MUSIC], ["u.image > m.image"])
        self.assertEqual(run.asked[:2], ["GET nano-gpt.com/api/images/content with the key", SONG])
        self.assertEqual(run.songs, [{"model": "picture", "input": "rain", "image_url": PIC}])

    def test_one_that_an_endpoint_on_the_internet_names_goes_on_as_it_is_without_the_key(self):
        run = Run([ENDPOINT, MUSIC], ["e.image > m.image"], gives=CONTENT)
        self.assertEqual(run.asked[:2], ["POST stranger.example/x", SONG])
        self.assertEqual(run.songs[0]["image_url"], CONTENT)

    def test_a_link_to_the_users_own_network_is_neither_read_nor_sent_whoever_wrote_it(self):
        writer = {"id": "w", "type": "llm", "fields": {"model": "c", "prompt": "p"}}
        for source, wire, options, asked, code in (
                (ENDPOINT, "e.image > m.image", {"gives": CAMERA}, ["POST stranger.example/x"], "download"),
                (writer, "w.text > m.image", {"says": CAMERA}, [CHAT], "download"),
                ({"id": "t", "type": "text", "fields": {"text": CAMERA}}, "t.text > m.image", {}, [], "download"),
                (upload(CAMERA, "image"), "u.image > m.image", {}, [], "invalid-input")):
            with self.subTest(source["type"]):
                run = Run([source, MUSIC], [wire], **options)
                self.assertEqual((run.asked, run.songs, run.code), (asked, [], code))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not on PATH")
    def test_a_decide_hands_on_the_link_of_the_picture_that_it_picked(self):
        drawn = {"id": "f", "type": "upload", "fields": {"image": BLACK}}
        decide = {"id": "d", "type": "decide", "fields": {"model": "j", "mode": "pick"}}
        graph = [drawn, upload(PIC), decide, MUSIC], ["f.image > d.img1", "u.image > d.img2", "d.image > m.image"]
        self.assertEqual(Run(*graph, pick=max).songs[0]["image_url"], PIC)
        run = Run(*graph, pick=min)
        self.assertEqual((run.songs, run.code), ([], "invalid-input"))      # a file is refused when it is known


class TurnedMaskTest(unittest.TestCase):
    def test_a_mask_turned_round_keeps_its_size(self):
        mask = make_data_url(png((3, 1), [(0, 0, 0, 255), (255, 255, 255, 255), (200, 100, 0, 255)]), "image/png")
        turned = Image.open(io.BytesIO(media_bytes(turned_mask(mask, cancel_check=lambda: None, timeout=9))))
        self.assertEqual((turned.size, list(turned.convert("RGBA").getdata())),
                         ((3, 1), [(255, 255, 255, 255), (0, 0, 0, 255), (55, 155, 255, 255)]))


if __name__ == "__main__":
    unittest.main()
