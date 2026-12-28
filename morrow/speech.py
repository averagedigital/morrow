"""Local speech processing. The transcription model is cached in the data volume."""

import asyncio
import io
import re
import subprocess
from functools import cached_property


class Speech:
    @cached_property
    def recognizer(self):
        from faster_whisper import WhisperModel

        return WhisperModel("tiny", device="cpu", compute_type="int8", cpu_threads=2)

    def decode(self, data):
        segments, _ = self.recognizer.transcribe(io.BytesIO(data), beam_size=1)
        return " ".join(segment.text.strip() for segment in segments).strip()

    async def transcribe(self, data):
        return await asyncio.to_thread(self.decode, data)

    def encode(self, text):
        language = "ru" if re.search("[А-Яа-яЁё]", text) else "en"
        wav = subprocess.run(
            ["espeak-ng", "--stdin", "--stdout", "-v", language],
            input=text.encode(),
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
        return subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-c:a",
                "libopus",
                "-f",
                "ogg",
                "pipe:1",
            ],
            input=wav,
            capture_output=True,
            check=True,
            timeout=45,
        ).stdout

    async def synthesize(self, text):
        return await asyncio.to_thread(self.encode, text)
