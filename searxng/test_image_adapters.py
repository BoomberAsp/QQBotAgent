"""Parser regressions for the SearXNG image built by this project."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from searx.engines import bing_images, brave, pinterest
from searx.exceptions import SearxEngineResponseException


class Results(list):
    types = SimpleNamespace(Image=SimpleNamespace)

    def add(self, item):
        self.append(item)


class BingImagesTests(unittest.TestCase):
    def test_empty_success_skips_html_parsing(self):
        for body in ("", " \r\n"):
            with self.subTest(body=body), patch.object(bing_images, "EngineResults", Results):
                response = SimpleNamespace(text=body, html=Mock())
                self.assertEqual(bing_images.response(response), [])
                response.html.assert_not_called()

    def test_nonempty_response_still_reaches_parser(self):
        response = SimpleNamespace(text="<html></html>", html=Mock(side_effect=ValueError("invalid HTML")))
        with patch.object(bing_images, "EngineResults", Results):
            with self.assertRaisesRegex(ValueError, "invalid HTML"):
                bing_images.response(response)
        response.html.assert_called_once()


class PinterestTests(unittest.TestCase):
    def test_empty_success_without_bookmark(self):
        response = Mock()
        response.json.return_value = {"resource_response": {"status": "success", "data": {"results": []}}}
        with patch.object(pinterest, "EngineResults", Results):
            self.assertEqual(pinterest.response(response), [])

    def test_nonempty_page_with_optional_bookmark(self):
        item = {"type": "pin", "id": "1", "title": "Illustration",
                "pinner": {"username": "artist", "full_name": "Test Artist"},
                "images": {"orig": {"url": "https://images.example.org/full.png", "width": 120, "height": 180},
                           "236x": {"url": "https://images.example.org/thumb.png"}}}
        response = Mock()
        for bookmark in (None, "next-page"):
            with self.subTest(bookmark=bookmark), patch.object(pinterest, "EngineResults", Results):
                resource = {"status": "success", "data": {"results": [item]}}
                if bookmark:
                    resource["bookmark"] = bookmark
                response.json.return_value = {"resource_response": resource}
                results = pinterest.response(response)
                self.assertEqual(results[-1].img_src, item["images"]["orig"]["url"])
                if bookmark:
                    self.assertEqual(results[0], {"engine_data": bookmark, "key": "bookmark"})
                else:
                    self.assertEqual(len(results), 1)

    def test_invalid_envelope_raises_response_error(self):
        response = Mock()
        for payload in ({"resource_response": {"status": "failure"}},
                        {"resource_response": {"status": "success", "data": {}}}):
            with self.subTest(payload=payload), patch.object(pinterest, "EngineResults", Results):
                response.json.return_value = payload
                with self.assertRaises(SearxEngineResponseException):
                    pinterest.response(response)


class BraveImagesTests(unittest.TestCase):
    def parse(self, *objects):
        response = SimpleNamespace(text='<script>kit.start(app, element, {data: [' +
                                   ",".join(objects) + ']});</script>')
        with (patch.object(brave, "brave_category", "images"),
              patch.object(brave, "EngineResults", Results),
              patch.object(brave, "Image", SimpleNamespace)):
            return brave.response(response)

    def test_plain_iife_and_mixed_payloads(self):
        origin = "https://source.example.org/post"
        title = "Sunflowers [1, 2]"
        lead = json.dumps({"type": "data", "data": {}})
        image = {"title": "TITLE", "url": "ORIGIN", "properties": {"url": "https://images.example.org/full.png"}}
        tail = json.dumps({"type": "data", "data": {"body": {"response": {"results": [image]}}}})
        plain = tail.replace('"ORIGIN"', json.dumps(origin)).replace('"TITLE"', json.dumps(title))
        body = tail.replace('"ORIGIN"', "a").replace('"TITLE"', "b")
        wrapped = "(function(a,b){return " + body + "})(" + json.dumps(origin) + "," + json.dumps(title) + ")"
        wrapped_lead = "(function(a){return " + lead + "})(null)"
        for first, second in ((lead, plain), (lead, wrapped), (wrapped_lead, wrapped)):
            with self.subTest(first=first, second=second):
                result, = self.parse(first, second)
                self.assertEqual((result.url, result.title), (origin, title))

    def test_explicit_no_results_is_a_healthy_empty_page(self):
        self.assertEqual(self.parse('{"data":{}}', '{"data":{"noResults":true}}'), [])

    def test_missing_payload_raises_response_error(self):
        response = SimpleNamespace(text="<html>Unexpected upstream response</html>")
        with patch.object(brave, "brave_category", "images"):
            with self.assertRaisesRegex(SearxEngineResponseException, "Unexpected Brave search payload"):
                brave.response(response)


if __name__ == "__main__":
    unittest.main()
