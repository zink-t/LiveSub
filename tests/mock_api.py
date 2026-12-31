"""A local stand-in for the OpenAI, ElevenLabs, DeepSeek and Gemini APIs that checks requests against their documented formats."""
import array
import base64
import io
import json
import re
import wave

from aiohttp import web

KEY = "test-key-1234567890"


def error(status, message, param=None, code=None):
    return web.json_response({"error": {"message": message, "param": param, "code": code}}, status=status)


def wav_seconds(data: bytes) -> float:
    with wave.open(io.BytesIO(data)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        return w.getnframes() / 16000


def translate(user: str) -> dict:
    asked = json.loads(user)
    lines = asked["lines"]
    if any("大阪さん" in x["text"] for x in lines):  # first guesses somebody who sounds quite different, then takes the hint
        who, reading, zh = ("愛さん", "あいさん", "爱") if "rejected_fixes" not in asked else (asked["maybe"][0]["meant"], "おうさかしずくさん", "雫") if "maybe" in asked else ("", "", "大阪")
        return {"fixes": [{"heard": "大阪さん", "sound": "おおさかさん", "meant": who, "reading": reading}], "translations": [{"id": x["id"], "zh": zh + x["text"]} for x in lines]}
    if "second_hearing" in asked and any("詰め込み" in x["text"] for x in lines):  # writes all it was given into this line
        return {"fixes": [], "translations": [{"id": x["id"], "zh": asked["second_hearing"] if "詰め込み" in x["text"] else "译"} for x in lines]}
    fixes = [{"heard": a, "meant": b} for a, b in (("rocked", "rocket"), ("invented", "word")) if any("rocked" in x["text"] for x in lines)]
    return {"fixes": fixes, "translations": [{"id": x["id"], "zh": "译：" + x["text"]} for x in lines]}


def study(background: str) -> dict:
    if "三人组" in background:
        if "再问就错" in background and "已经写出" in background:
            return {"roles": "?"}
        rest = "已经写出的角色或成员】\nA\n主要角色或成员应有 3 人，上面只有 1 人" in background
        return {"about": "" if rest else "三人组的节目", "short": [], "members": 3, "roles": [{"name": x, "reading": "", "nick": "", "zh": x} for x in ("BC" if rest else "A")],
                "songs": [] if rest else [{"name": "S", "reading": "", "zh": "S"}]}
    if "星舰" not in background:
        return {"about": "", "short": [], "terms": []}
    return {"about": "星舰的  发射直播", "short": [{"name": "Starship", "reading": "", "zh": "星舰"}],
            "people": [{"name": "ひなた", "reading": "", "nick": "ひなちゃん", "zh": ""}], "terms": [{"name": "スマブラ", "reading": "すまぶら", "zh": ""}, {"name": ""}, "junk", {"name": "Starship", "reading": "", "zh": "重复"}]}


class MockApi:
    def __init__(self):
        self.log = []
        self.failures = 0
        self.replies = []  # what recognition answers, one after the other; afterwards the usual two sentences
        self.heard = []  # the same for the chat models that listen
        self.app = web.Application(client_max_size=32 << 20)
        self.app.add_routes([
            web.post("/{base:v1|ds}/chat/completions", self.chat), web.post("/v1/completions", self.plamo), web.post("/v1/audio/transcriptions", self.stt),
            web.post("/v1/responses", self.listen), web.post("/gem/interactions", self.gemini_words),
            web.post("/el/speech-to-text", self.scribe), web.post("/ds/v1/tools/asr", self.deepseek_asr), web.post("/gem/models/{m}:generateContent", self.gemini),
            web.get("/v1/models", self.models), web.get("/gem/models", self.gemini_models),
        ])

    async def models(self, r):
        return web.json_response({"data": [{"id": "b"}, {"id": "a"}]})

    async def gemini_models(self, r):
        return web.json_response({"models": [
            {"name": "models/g1", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/emb", "supportedGenerationMethods": ["embedContent"]}]})

    async def plamo(self, r):
        """Translates line by line, but runs two lines into one if there are three or more, and says nothing to ……."""
        b = await r.json()
        self.log.append(b)
        head, end = "<|plamo:tag|>input<|plamo:key|>lang<|plamo:val|>", "<|plamo:tag|>output<|plamo:key|>lang<|plamo:val|>zh<|plamo:msg|>"
        assert b["prompt"].startswith("<|plamo:tag|>dataset<|plamo:msg|>translation<|plamo:tag|>") and b["prompt"].endswith(end)
        lines = b["prompt"].removesuffix(end).split(head)[-1].split("<|plamo:msg|>")[1].split("\n")
        rows = ["" if x == "……" else "译：" + x for x in lines]
        text = "\n".join([rows[0] + rows[1], *rows[2:]] if len(rows) > 2 else rows)
        return web.json_response({"choices": [{"text": text}], "usage": {"prompt_tokens": 50, "completion_tokens": 9}})

    async def chat(self, r):
        b = await r.json()
        self.log.append(b)
        if r.headers.get("Authorization") != f"Bearer {KEY}":
            return error(401, "Incorrect API key provided: sk-abcdefghijk", None, "invalid_api_key")
        openai = r.match_info["base"] == "v1" and b["messages"][0]["role"] == "developer"
        studying = '"terms"' in b["messages"][0]["content"]
        if openai:
            assert "max_tokens" not in b
            if b["model"] == "deep" and b["reasoning_effort"] == "none":
                return error(400, "Unsupported value: 'reasoning_effort' does not support 'none' with this model. Supported values are: 'low', 'medium' and 'high'.", "reasoning_effort")
            if b["reasoning_effort"] != "none" and "temperature" in b:
                return error(400, "Unsupported value: 'temperature' does not support 0.3 with reasoning.", "temperature")
            schema = b["response_format"]["json_schema"]
            assert schema["strict"] and schema["schema"]["additionalProperties"] is False
            assert list(schema["schema"]["properties"]) == schema["schema"]["required"]
        if r.match_info["base"] == "ds":
            assert b["thinking"] == {"type": "disabled"} and b["response_format"] == {"type": "json_object"}
            assert "json" in (b["messages"][0]["content"] + b["messages"][1]["content"]).lower()
        model = b["model"]
        if model == "picky" and "temperature" in b:
            return error(400, "Unsupported parameter: 'temperature' is not supported with this model.", "temperature")
        if model == "missing":
            return error(404, "The model does not exist")
        if model == "flaky" and self.failures < 2:
            self.failures += 1
            return error(500, "server error")
        text = json.dumps((study if studying else translate)(b["messages"][-1]["content"]), ensure_ascii=False)
        if model == "chatty":
            text = f"好的，以下是翻译：\n```json\n{text}\n```"
        if model == "lazy" and len(self.log) == 1:  # forgets a line the first time
            d = json.loads(text)
            text = json.dumps({"translations": d["translations"][:1]})
        return web.json_response({"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}})

    async def stt(self, r):
        form = await r.post()
        wav = form["file"].file.read()
        self.log.append({"form": [(k, v) for k, v in form.items() if isinstance(v, str)], "seconds": wav_seconds(wav), "loudest": max(array.array("h", wav[44:]))})
        if form["model"].startswith("gpt-transcribe") and "language" in form:
            return error(400, "Use languages", "language")
        if form["model"] == "old" and "prompt" in form:
            return error(400, "prompt is not supported", "prompt")
        return web.json_response(self.replies.pop(0) if self.replies else {"text": "This is the first sentence. And here comes the second one!", "languages": [{"code": "en"}]})

    def utterances(self) -> str:
        return self.heard.pop(0) if self.heard else "[0.3] First line.\n[2.4] Second line, a bit longer."

    async def listen(self, r):
        b = await r.json()
        self.log.append(b)
        if b["model"] == "missing" or r.headers.get("Authorization") != f"Bearer {KEY}":
            return error(404 if b["model"] == "missing" else 401, "No such model or key")
        sound, asked = b["input"][0]["content"]
        head, _, data = sound["audio_url"].partition(",")
        assert b["store"] is False and b["reasoning"] == {"effort": "low"} and "like [3.4]" in b["instructions"] and asked["type"] == "input_text"
        assert (sound["type"], head) == ("input_audio", "data:audio/wav;base64") and wav_seconds(base64.b64decode(data)) > 0
        return web.json_response({"output": [{"type": "reasoning", "summary": []}, {"type": "message", "content": [{"type": "output_text", "text": self.utterances()}]}],
                                  "usage": {"input_tokens": 300, "output_tokens": 40}})

    async def gemini_words(self, r):
        b = await r.json()
        self.log.append(b)
        assert r.headers["x-goog-api-key"] == KEY and b["store"] is False and b["input"][0]["mime_type"] == "audio/wav"
        assert b["generation_config"]["transcription_config"]["mode"] == {"type": "verbatim", "timestamp_granularities": ["word"]}
        text, notes, t = self.heard.pop(0) if self.heard else "This is the first sentence. And here comes the second one!", [], 0.1
        for m in re.finditer(r"[A-Za-z0-9]+|[^\sA-Za-z0-9。、!.]", text):
            notes.append({"type": "word_info", "text": m[0], "start_index": len(text[:m.start()].encode()), "end_index": len(text[:m.end()].encode()),
                          "start_offset": f"{t:.3f}s", "end_offset": f"{t + 0.3:.3f}s"})
            t += 0.35
        return web.json_response({"steps": [{"type": "model_output", "content": [{"type": "text", "text": text, "annotations": notes}]}],
                                  "usage": {"total_input_tokens": 150, "total_output_tokens": 30}})

    async def scribe(self, r):
        if r.headers.get("xi-api-key") != KEY:
            return web.json_response({"detail": {"type": "authentication_error", "code": "invalid_api_key", "message": "Invalid API key sk_abcdefghijk", "status": "invalid_api_key"}}, status=401)
        form = await r.post()
        pcm, terms = form["file"].file.read(), form.getall("keyterms", [])
        self.log.append({"form": [(k, v) for k, v in form.items() if isinstance(v, str)], "seconds": len(pcm) / 32000, "terms": terms})
        assert form["file_format"] == "pcm_s16le_16" and not pcm.startswith(b"RIFF") and len(terms) <= 100
        if form["model_id"] == "broke":
            return web.json_response({"detail": {"status": "quota_exceeded", "message": "This request exceeds your quota."}}, status=401)
        if form["model_id"] == "old" and terms:
            return web.json_response({"detail": [{"loc": ["body", "keyterms", 0], "msg": "not supported by this model", "type": "value_error"}]}, status=422)
        words, t = [], 0.1
        for i, w in enumerate("This is the first sentence. And here comes the second one!".split()):
            words += [{"text": " ", "start": t, "end": t + 0.1, "type": "spacing"}] * (i > 0) + [{"text": w, "start": t + 0.1, "end": t + 0.3, "type": "word", "logprob": -0.1}]
            t += 0.35
        return web.json_response({"language_code": "eng", "language_probability": 0.98, "text": "", "words": words})

    async def deepseek_asr(self, r):
        form = await r.post()
        if list(form) != ["file"]:
            return error(400, "unknown field")
        self.log.append({"seconds": wav_seconds(form["file"].file.read())})
        return web.json_response({"text": "<|fim_prefix|>This is the first sentence. And here comes the second one!"})

    async def gemini(self, r):
        b = await r.json()
        self.log.append(b)
        if r.headers.get("x-goog-api-key") != KEY:
            return error(400, "API key not valid. Please pass a valid API key.", code="INVALID_ARGUMENT")
        gen, parts, system = b["generationConfig"], b["contents"][-1]["parts"], b["systemInstruction"]["parts"][0]["text"]
        level = gen.get("thinkingConfig", {}).get("thinkingLevel")
        if "nothink" in r.path and level or "carbon" in r.path and level == "MINIMAL":
            return error(400, f"Thinking level {level} is not supported for this model.")
        audio = [p["inlineData"] for p in parts if "inlineData" in p]
        if audio:
            assert audio[0]["mimeType"] == "audio/wav" and wav_seconds(base64.b64decode(audio[0]["data"])) > 0
            assert "responseMimeType" not in gen and "like [3.4]" in system
            out = self.utterances()
        else:
            assert gen["responseMimeType"] == "application/json"
            out = json.dumps((study if '"terms"' in system else translate)(parts[-1]["text"]), ensure_ascii=False)
        return web.json_response({"candidates": [{"content": {"parts": [{"text": out}]}}],
                                  "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 40}})
