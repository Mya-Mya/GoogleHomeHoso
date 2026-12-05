from abc import ABC, abstractmethod
from io import BytesIO
import asyncio
import base64
import subprocess

from edge_tts import Communicate
from gtts import gTTS

EDGE_TTS_VOICE = "ja-JP-NanamiNeural"
VOICE_GTTS = "gtts"
VOICE_EDGE_TTS = "edge-tts"


class TTSEngine(ABC):
    """
    Base class for text-to-speech engines.
    """

    @abstractmethod
    def synthesize(self, text: str, speed: float = 1.0) -> bytes:
        """
        Returns MP3 bytes of the text read aloud at the given speed.
        """

    @staticmethod
    def _check_speed(speed: float) -> None:
        if speed <= 0:
            raise ValueError("speed must be positive")


class GTTSEngine(TTSEngine):
    """
    Japanese speech synthesis using gTTS. Speed is adjusted afterwards with ffmpeg.
    """

    def __init__(self, lang: str = "ja"):
        self.lang = lang

    def synthesize(self, text: str, speed: float = 1.0) -> bytes:
        self._check_speed(speed)
        audio = self._synthesize(text)
        return self._apply_speed(audio, speed)

    def _synthesize(self, text: str) -> bytes:
        buf = BytesIO()
        gTTS(text=text, lang=self.lang, slow=False).write_to_fp(buf)
        return buf.getvalue()

    @staticmethod
    def _atempo_chain(speed: float) -> str:
        filters = []
        remaining = speed
        while remaining > 2.0:
            filters.append("atempo=2.0")
            remaining /= 2.0
        while remaining < 0.5:
            filters.append("atempo=0.5")
            remaining /= 0.5
        filters.append(f"atempo={remaining:.6f}")
        return ",".join(filters)

    @classmethod
    def _apply_speed(cls, audio: bytes, speed: float) -> bytes:
        if speed == 1.0:
            return audio

        result = subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-filter:a",
                cls._atempo_chain(speed),
                "-f",
                "mp3",
                "pipe:1",
            ],
            input=audio,
            capture_output=True,
            check=True,
        )
        return result.stdout


class EdgeTTSEngine(TTSEngine):
    """
    Japanese speech synthesis using edge-tts with the fixed voice EDGE_TTS_VOICE.
    Speed is passed to edge-tts as its native rate option.
    """

    def __init__(self, voice: str = EDGE_TTS_VOICE):
        self.voice = voice

    def synthesize(self, text: str, speed: float = 1.0) -> bytes:
        self._check_speed(speed)
        audio = asyncio.run(self._stream_audio(text, self._rate(speed)))
        if not audio:
            raise ValueError(f"edge-tts returned no audio for voice {self.voice!r}")
        return audio

    @staticmethod
    def _rate(speed: float) -> str:
        return f"{round((speed - 1.0) * 100):+d}%"

    async def _stream_audio(self, text: str, rate: str) -> bytes:
        communicate = Communicate(text=text, voice=self.voice, rate=rate)
        chunks = []
        async for message in communicate.stream():
            if message["type"] == "audio" and "data" in message:
                chunks.append(message["data"])
        return b"".join(chunks)


def create_tts_engine(voice: str = "") -> TTSEngine:
    """
    Selects the engine by name: "" or "gtts" gives GTTSEngine, "edge-tts" gives EdgeTTSEngine.
    Raises ValueError for any other name.
    """
    name = voice.strip().lower()
    if name in ("", VOICE_EDGE_TTS):
        return EdgeTTSEngine()
    if name == VOICE_EDGE_TTS:
        return GTTSEngine()
    raise ValueError(f"Unknown voice {voice!r}. Use {VOICE_GTTS!r} or {VOICE_EDGE_TTS!r}.")


def text_to_data_url(text: str) -> str:
    """
    Outputs data:audio/mpeg;base64,... formed audio.
    """
    audio_data = create_tts_engine().synthesize(text)
    return "data:audio/mpeg;base64," + base64.b64encode(audio_data).decode()


if __name__ == "__main__":
    from argparse import ArgumentParser
    from pathlib import Path

    parser = ArgumentParser("TTS")
    parser.add_argument("text", help="Transcript to read")
    parser.add_argument(
        "-s", "--speed", type=float, help="Speed (default: 1.0)", default=1.0
    )
    parser.add_argument(
        "-v",
        "--voice",
        type=str,
        help="Engine: 'gtts' (default) or 'edge-tts' (ja-JP-NanamiNeural)",
        default="",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=str,
        help="Output filename (default: out.wav)",
        default="./out.wav",
    )
    args = parser.parse_args()
    audio = create_tts_engine(args.voice).synthesize(args.text, args.speed)
    Path(args.output).write_bytes(audio)
