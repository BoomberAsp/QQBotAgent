"""Provider fixtures for Sightengine verdicts and byte-level redaction checks."""
import base64
import io
import json
import os
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer
from PIL import Image

from agent import image_moderation as moderation, media_tools


def png(color, *, cover=None, fill="black"):
    output = io.BytesIO()
    image = Image.new("RGB", (32, 32), color)
    if cover:
        image.paste(fill, cover)
    image.save(output, format="PNG")
    return output.getvalue()


def scores(nudity=0.01, minor=0.01, *, artificial=False, gore=0.01, private=(), very_suggestive=0.01):
    return {
        "nudity": {
            **dict.fromkeys(moderation._EXPLICIT_SCORES, nudity),
            "very_suggestive": very_suggestive,
            "suggestive": 0.01,
            "none": 1 - nudity,
        },
        "faces": [] if artificial else [{"attributes": {"age": {"minor": minor}}}],
        "artificial_faces": [{"x1": 0.1}] if artificial else [],
        "gore": {"prob": gore},
        "text": {"detected_categories": list(private)},
    }


class ModerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        credentials = patch.dict(os.environ, SIGHTENGINE_API_USER="fixture", SIGHTENGINE_API_SECRET="fixture")
        credentials.start()
        self.addCleanup(credentials.stop)
        self.original = png("red")
        self.transformed = png("red", cover=(10, 10, 22, 22), fill="gray")
        self.masked = png("red", cover=(6, 6, 26, 26))

    def transform(self, data):
        return {"transform": {"base64": base64.b64encode(data).decode(), "content-type": "image/png"}}

    async def test_transform_output_must_pass_second_check(self):
        provider = AsyncMock(side_effect=[scores(0.9), self.transform(self.transformed), scores()])
        with patch.object(moderation, "_request", provider):
            outcome = await moderation.moderate(self.original)
        self.assertEqual(outcome.state, "redacted")
        self.assertEqual(outcome.data, self.masked)
        self.assertEqual([call.args[1] for call in provider.await_args_list],
                         ["check.json", "transform.json", "check.json"])
        self.assertEqual(provider.await_args_list[1].kwargs, {"concepts": "nudity"})
        self.assertEqual(provider.await_args_list[2].args[2], self.masked)

    async def test_http_upload_uses_expected_fields_and_rechecks_the_redaction(self):
        posted = []

        async def endpoint(request):
            form = await request.post()
            upload = form["media"]
            self.assertEqual(upload.content_type, "image/png")
            self.assertEqual((form["api_user"], form["api_secret"]), ("fixture", "fixture"))
            posted.append((request.path, upload.file.read()))
            if request.path == "/transform.json":
                self.assertEqual(form["concepts"], "nudity")
                return web.json_response({"status": "success"} | self.transform(self.transformed))
            result = scores(0.9 if len(posted) == 1 else 0.01)
            if form["models"] == "nudity-2.1,faces":
                # The face detector does not return the age model's output.
                result["faces"] = []
                del result["artificial_faces"]
            else:
                self.assertEqual(form["models"], "nudity-2.1,face-age,gore-2.0,text-content-2.0")
                self.assertEqual(form["text_categories"], "email,phone_number,ssn,ip_address")
                self.assertEqual(form["opt_countries"], "cn,jp,us")
            return web.json_response({"status": "success"} | result)

        app = web.Application()
        app.router.add_post("/check.json", endpoint)
        app.router.add_post("/transform.json", endpoint)
        async with TestServer(app) as server:
            with (patch.object(moderation, "_API", str(server.make_url("/"))),
                  patch.dict(os.environ, MEDIA_DOWNLOAD_PROXY=""),
                  patch.object(moderation.aiohttp, "ClientSession", wraps=moderation.aiohttp.ClientSession) as session):
                result = await moderation.moderate(self.original)
        self.assertEqual(session.call_args.kwargs["timeout"].total, 60)
        self.assertEqual(result.data, self.masked)
        self.assertEqual(posted, [
            ("/check.json", self.original), ("/transform.json", self.original), ("/check.json", self.masked),
        ])

    async def test_original_does_not_use_the_highly_suggestive_recheck_threshold(self):
        response = scores(artificial=True, very_suggestive=0.90)
        response["nudity"].update(none=0.001, mildly_suggestive=0.99)
        with patch.object(moderation, "_request", AsyncMock(return_value=response)) as provider:
            result = await moderation.moderate(self.original, pixiv=True)
        self.assertEqual(result, moderation.Result("clean", "passed", self.original))
        provider.assert_awaited_once()

    async def test_highly_suggestive_threshold_blocks_only_above_limit_after_redaction(self):
        for score, expected in (
                (0.98, moderation.Result("redacted", "passed", self.masked)),
                (0.981, moderation.Result("blocked", "very_suggestive"))):
            provider = AsyncMock(side_effect=[
                scores(0.90, very_suggestive=0.90), self.transform(self.transformed),
                scores(very_suggestive=score),
            ])
            with self.subTest(score=score), patch.object(moderation, "_request", provider):
                self.assertEqual(await moderation.moderate(self.original), expected)
            self.assertEqual([call.args[1] for call in provider.await_args_list],
                             ["check.json", "transform.json", "check.json"])

    def test_explicit_content_and_minor_safeguards_use_their_own_thresholds(self):
        self.assertEqual(moderation._review(scores(0.25)), ("redact", "adult_content"))
        response = scores(minor=0.75)
        response["nudity"]["none"] = 0.29
        self.assertEqual(moderation._review(response), ("blocked", "possible_minor"))

    async def test_complete_age_response_without_faces_can_clear_a_safe_image(self):
        response = scores() | {"faces": []}
        with patch.object(moderation, "_request", AsyncMock(return_value=response)):
            result = await moderation.moderate(self.original)
        self.assertEqual((result.state, result.data), ("clean", self.original))

    async def test_missing_incomplete_or_unavailable_check_never_sends(self):
        face_only_response = scores() | {"faces": []}
        del face_only_response["artificial_faces"]
        missing_ocr = scores()
        del missing_ocr["text"]
        for result in (TimeoutError(), face_only_response, missing_ocr, {"nudity": {"none": 1}}, scores(minor=float("nan"))):
            with self.subTest(result=result), patch.object(moderation, "_request", AsyncMock(side_effect=[result])):
                outcome = await moderation.moderate(self.original)
                self.assertEqual(outcome.state, "unavailable")
                self.assertIsNone(outcome.data)
        with patch.dict(os.environ, SIGHTENGINE_API_SECRET=""):
            self.assertEqual((await moderation.moderate(self.original)).code, "missing_credentials")

    async def test_gore_and_private_text_never_pass_or_fall_back_to_links(self):
        cases = ((scores(gore=0.9), "gore"), (scores(private=("phone_number",)), "private_information"))
        for response, code in cases:
            for after_redaction in (False, True):
                replies = [scores(0.9), self.transform(self.transformed), response] if after_redaction else [response]
                with self.subTest(code=code, after_redaction=after_redaction):
                    with patch.object(moderation, "_request", AsyncMock(side_effect=replies)) as provider:
                        result = await moderation.moderate(self.original)
                    self.assertEqual(result, moderation.Result("blocked", code))
                    self.assertEqual(provider.await_count, len(replies))

    async def test_age_signal_or_missing_illustration_age_blocks_before_transform(self):
        for result in (scores(0.9, minor=0.6), scores(0.9, artificial=True)):
            with self.subTest(result=result), patch.object(moderation, "_request", AsyncMock(return_value=result)) as provider:
                outcome = await moderation.moderate(self.original)
                self.assertEqual(outcome.state, "blocked")
                self.assertIsNone(outcome.data)
                provider.assert_awaited_once()

    async def test_verified_pixiv_illustration_still_requires_redaction_and_review(self):
        image_type = {"type": {"illustration": 0.99, "photo": 0.01}}
        cases = (
            (scores(artificial=True), "redacted", "passed", self.masked),
            (scores(0.9, artificial=True), "link_only", "redaction_not_cleared", None),
            (scores(artificial=True, very_suggestive=0.99), "blocked", "very_suggestive", None),
            (scores(minor=0.75), "blocked", "possible_minor", None),
        )
        for recheck, state, code, data in cases:
            provider = AsyncMock(side_effect=[
                scores(0.9, artificial=True), image_type, self.transform(self.transformed), recheck,
            ])
            with self.subTest(state=state), patch.object(moderation, "_request", provider):
                result = await moderation.moderate(self.original, pixiv=True)
                self.assertEqual(result, moderation.Result(state, code, data))
            self.assertEqual([call.args[1] for call in provider.await_args_list],
                             ["check.json", "check.json", "transform.json", "check.json"])
            self.assertEqual(provider.await_args_list[1].kwargs, {"models": "type"})
            self.assertEqual(provider.await_args_list[-1].args[2], self.masked)

    async def test_pixiv_unknown_photo_or_human_face_keeps_the_age_gate(self):
        original = scores(0.9, artificial=True)
        cases = (
            ([original, {"type": {"illustration": 0.91, "photo": 0.09}}], "unverified_age"),
            ([original, {"type": {"illustration": 0.02, "photo": 0.98}}], "unverified_age"),
            ([original, TimeoutError()], "unverified_age"),
            ([scores(0.9, minor=0.75) | {"artificial_faces": original["artificial_faces"]}], "possible_minor"),
            ([scores(0.9) | {"artificial_faces": original["artificial_faces"]}], "unverified_age"),
        )
        for replies, code in cases:
            provider = AsyncMock(side_effect=replies)
            with self.subTest(code=code), patch.object(moderation, "_request", provider):
                result = await moderation.moderate(self.original, pixiv=True)
                self.assertEqual(result, moderation.Result("blocked", code))
            self.assertEqual(provider.await_count, len(replies))

    async def test_minor_signal_discovered_during_recheck_blocks_the_redacted_copy(self):
        provider = AsyncMock(side_effect=[scores(0.9), self.transform(self.transformed), scores(minor=0.6)])
        with patch.object(moderation, "_request", provider):
            result = await moderation.moderate(self.original)
        self.assertEqual((result.state, result.code, result.data), ("blocked", "possible_minor", None))

    async def test_invalid_no_op_or_failed_redaction_falls_back_to_link(self):
        cases = ([TimeoutError()], [self.transform(self.original)], [self.transform(png("black"))],
                 [self.transform(self.transformed), scores(0.9)])
        for responses in cases:
            provider = AsyncMock(side_effect=[scores(0.9), *responses])
            with self.subTest(responses=len(responses)), patch.object(moderation, "_request", provider):
                outcome = await moderation.moderate(self.original)
                self.assertEqual(outcome.state, "link_only")
                self.assertIsNone(outcome.data)

    async def test_safe_original_can_be_used_and_test_mode_changes_only_search(self):
        with patch.object(moderation, "_request", AsyncMock(return_value=scores())) as provider:
            outcome = await moderation.moderate(self.original)
        self.assertEqual((outcome.state, outcome.data), ("clean", self.original))
        provider.assert_awaited_once()

        class Upstream:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, _limit):
                return json.dumps({"results": []}).encode()

        with patch("urllib.request.urlopen", return_value=Upstream()) as searx:
            for enabled, secret, expected in (("0", "fixture", "2"), ("1", "fixture", "0"), ("1", "", "2")):
                with patch.dict(os.environ, IMAGE_MODERATION_TEST_MODE=enabled, SIGHTENGINE_API_SECRET=secret):
                    media_tools._image_search_results("test")
                    params = parse_qs(urlsplit(searx.call_args.args[0].full_url).query)
                    self.assertEqual(params["safesearch"], [expected])
