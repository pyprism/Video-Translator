"""Video translation pipeline: extract audio -> chunk -> transcribe -> translate -> TTS -> fit -> mux."""
import asyncio
import base64
import json
import re
import subprocess
import threading
import warnings
from pathlib import Path

import httpx
import numpy as np
import scipy.io.wavfile as wavfile

from . import config, glossary
from .languages import Lang

MAX_CHUNK = 20.0      # seconds of audio per Ollama call
MIN_CHUNK = 0.4
PAD = 0.15
MAX_SPEEDUP = 1.6     # atempo cap when dubbed speech is longer than its slot
TRANSLATE_TRIES = 3   # per segment, before it is left silent
RETRY_DELAYS = (2, 8) # seconds before the second and third attempt of an Ollama call

CANCEL = threading.Event()   # set to stop the running job (there is only one worker)


class Cancelled(Exception):
    pass


def check_cancelled() -> None:
    if CANCEL.is_set():
        raise Cancelled("Cancelled")


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {p.stderr.strip()[-500:]}")
    return p


def probe_duration(path: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", str(path)]).stdout
    return float(out.strip())


def video_duration(video: Path, wav: Path) -> float:
    """Length from the container. Streamed webm/mkv files (browser recordings) record none ("N/A"),
    so the length of the extracted audio stands in."""
    try:
        return probe_duration(video)
    except ValueError:
        return probe_duration(wav)


def has_audio(path: Path) -> bool:
    out = run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
               "stream=codec_type", "-of", "csv=p=0", str(path)]).stdout
    return bool(out.strip())


def extract_audio(video: Path, wav: Path) -> None:
    run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(wav)])


def speech_segments(wav: Path, dur: float) -> list[tuple[float, float]]:
    """Split on silence, greedily merge speech into chunks of <= MAX_CHUNK seconds."""
    p = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(wav), "-af",
                        "silencedetect=noise=-35dB:d=0.4", "-f", "null", "-"],
                       capture_output=True, text=True)
    silences, start = [], None
    for line in p.stderr.splitlines():
        if m := re.search(r"silence_start: ([\d.]+)", line):
            start = float(m[1])
        elif m := re.search(r"silence_end: ([\d.]+)", line):
            silences.append((start or 0.0, float(m[1])))
            start = None
    if start is not None:
        silences.append((start, dur))

    speech, cur = [], 0.0
    for s, e in silences:
        if s - cur > MIN_CHUNK:
            speech.append((cur, s))
        cur = e
    if dur - cur > MIN_CHUNK:
        speech.append((cur, dur))

    pieces = []  # hard-split anything longer than MAX_CHUNK
    for s, e in speech:
        while e - s > MAX_CHUNK:
            pieces.append((s, s + MAX_CHUNK))
            s += MAX_CHUNK
        pieces.append((s, e))

    merged: list[list[float]] = []
    for s, e in pieces:
        if merged and e - merged[-1][0] <= MAX_CHUNK:
            merged[-1][1] = e
        else:
            merged.append([s, e])
    return [(max(0.0, s - PAD), min(dur, e + PAD)) for s, e in merged]


def cut_chunk(wav: Path, s: float, e: float, out: Path) -> None:
    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{s:.3f}", "-t", f"{e - s:.3f}", "-i", str(wav),
         "-ac", "1", "-ar", "16000", str(out)])


_transport: httpx.AsyncBaseTransport | None = None      # replaced by tests


async def _stream_chat(body: dict) -> str:
    parts = []
    timeout = httpx.Timeout(1800, connect=15)      # the first token can take minutes on CPU
    async with httpx.AsyncClient(timeout=timeout, transport=_transport) as client:
        async with client.stream("POST", f"{config.OLLAMA_URL}/api/chat", json=body) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line.strip():
                    continue
                data = json.loads(line)
                if data.get("error"):
                    raise RuntimeError(f"Ollama: {data['error']}")
                parts.append(data.get("message", {}).get("content", ""))
                if data.get("done"):
                    return "".join(parts).strip()
    raise httpx.RemoteProtocolError("Ollama closed the connection before finishing")


async def _cancellable(body: dict) -> str:
    """Run the request, dropping the connection (which stops Ollama) if the job is cancelled."""
    task = asyncio.ensure_future(_stream_chat(body))
    while not (await asyncio.wait({task}, timeout=0.5))[0]:
        if CANCEL.is_set():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise Cancelled("Cancelled")
    return task.result()


def ollama_chat(prompt: str, audio: Path | None = None) -> str:
    msg = {"role": "user", "content": prompt}
    if audio is not None:
        msg["images"] = [base64.b64encode(audio.read_bytes()).decode()]
    body = {"model": config.OLLAMA_MODEL, "stream": True, "think": False, "messages": [msg]}
    for delay in (*RETRY_DELAYS, None):
        check_cancelled()
        try:
            return asyncio.run(_cancellable(body))
        except httpx.HTTPStatusError as e:
            if delay is None or e.response.status_code < 500:
                raise
        except httpx.TransportError as e:
            if delay is None or isinstance(e, httpx.ReadTimeout):    # do not repeat a 30 min wait
                raise
        if CANCEL.wait(delay):
            raise Cancelled("Cancelled")


def transcribe(chunk: Path) -> str:
    text = ollama_chat("Transcribe this audio verbatim in its original spoken language. "
                       "Output only the transcript text. If there is no speech, output exactly NO_SPEECH.",
                       chunk)
    return "" if "NO_SPEECH" in text else text


def translate(text: str, context: str, lang: Lang) -> str:
    prompt = (f"Translate the TEXT into natural, fluent {lang.name}, written in its native script. "
              f"Use correct domain terms. Write all numbers out as {lang.name} words. "
              f"{glossary.hint(text, lang)}"
              "If the TEXT is already in that language, repeat it unchanged. "
              "Output only the translation, nothing else.\n\n"
              f"Context for disambiguation (do not translate):\n{context[-3000:]}\n\nTEXT:\n{text}")
    return ollama_chat(prompt).strip().strip('"“”')


class Tts:
    """Lazy, thread-safe MMS-TTS (CPU). One model per language."""
    _lock = threading.Lock()
    _models: dict[str, tuple] = {}

    @classmethod
    def synth(cls, text: str, lang: Lang) -> tuple[np.ndarray, int]:
        import torch
        with cls._lock:
            if lang.code not in cls._models:
                with warnings.catch_warnings():
                    # transformers' VITS code still calls torch.jit.script at import; harmless.
                    # Python 3.14+ words the warning differently.
                    warnings.filterwarnings("ignore", message=r"`torch\.jit\.script` is (deprecated|not supported)")
                    from transformers import AutoTokenizer, VitsModel
                cls._models[lang.code] = (AutoTokenizer.from_pretrained(lang.tts_model),
                                          VitsModel.from_pretrained(lang.tts_model).eval())
            tok, model = cls._models[lang.code]
            inputs = tok(text, return_tensors="pt")
            sr = model.config.sampling_rate
            if inputs["input_ids"].shape[-1] < 2:    # nothing the voice can pronounce
                return np.zeros(0, dtype=np.float32), sr
            torch.manual_seed(0)
            with torch.no_grad():
                wave = model(**inputs).waveform[0]
            return wave.numpy().astype(np.float32), sr


def fit_to_slot(audio: np.ndarray, sr: int, slot: float, tmp: Path) -> np.ndarray:
    """Speed speech up (never slow down) so it fits the slot, capped at MAX_SPEEDUP."""
    dur = len(audio) / sr
    ratio = dur / slot if slot > 0 else 1.0
    if ratio <= 1.05:
        return audio
    ratio = min(ratio, MAX_SPEEDUP)
    src, dst = tmp.with_suffix(".in.wav"), tmp.with_suffix(".out.wav")
    wavfile.write(src, sr, audio)
    run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-filter:a", f"atempo={ratio:.3f}",
         "-c:a", "pcm_f32le", str(dst)])
    _, out = wavfile.read(dst)
    return out.astype(np.float32)


def video_codec(path: Path) -> str:
    return run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                "stream=codec_name", "-of", "csv=p=0", str(path)]).stdout.strip().strip(",")


def can_copy_video(path: Path) -> bool:
    """Only 8-bit 4:2:0 H.264 plays in every browser; everything else is re-encoded."""
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=codec_name,pix_fmt", "-of", "default=nw=1", str(path)]).stdout
    info = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return info.get("codec_name") == "h264" and info.get("pix_fmt") in ("yuv420p", "yuvj420p")


def mux(video: Path, dub: Path, out: Path, hold: float = 0.0) -> None:
    """Replace the audio. `hold` seconds of the last frame are added when the speech runs longer."""
    if hold <= 0 and can_copy_video(video):
        vcodec = ["-c:v", "copy"]
    else:
        filters = [f"tpad=stop_mode=clone:stop_duration={hold:.3f}"] if hold > 0 else []
        filters.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")
        vcodec = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-vf", ",".join(filters)]
    run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-i", str(dub), "-map", "0:v:0", "-map", "1:a:0",
         *vcodec, "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
         "-movflags", "+faststart", str(out)])


def process(video: Path, work: Path, out: Path, lang: Lang, update) -> list[dict]:
    """Dub `video` into `lang`, writing `out`. update(stage, progress) reports status. Returns segments."""
    if not has_audio(video):
        raise RuntimeError("Video has no audio track")
    work.mkdir(exist_ok=True)

    update("Extracting audio", 0.01)
    wav = work / "audio.wav"
    extract_audio(video, wav)
    dur = video_duration(video, wav)

    segs = speech_segments(wav, dur)
    if not segs:
        raise RuntimeError("No speech detected in the video")
    n = len(segs)
    items = [{"start": s, "end": e, "text": "", "translated": ""} for s, e in segs]

    # transcribe (dominant cost on CPU): 3% -> 75%
    for i, it in enumerate(items):
        update(f"Transcribing {i + 1}/{n}", 0.03 + 0.72 * i / n)
        chunk = work / f"chunk{i}.wav"
        cut_chunk(wav, it["start"], it["end"], chunk)
        it["text"] = transcribe(chunk)
        chunk.unlink(missing_ok=True)
    spoken = [it for it in items if it["text"]]
    if not spoken:
        raise RuntimeError("Model found no speech in the audio")

    # translate: 75% -> 90%
    full = " ".join(it["text"] for it in spoken)
    for i, it in enumerate(spoken):
        update(f"Translating {i + 1}/{len(spoken)}", 0.75 + 0.15 * i / len(spoken))
        for _ in range(TRANSLATE_TRIES):
            it["translated"] = translate(it["text"], full, lang)
            if lang.matches(it["translated"]):
                break
        else:
            it["skipped"] = True

    # TTS + fit + assemble: 90% -> 98%
    sr_out = 16000
    placed: list[tuple[int, np.ndarray]] = []
    cursor = 0.0
    voiced = [it for it in spoken if not it.get("skipped")]
    if not voiced:
        raise RuntimeError(f"Translation produced no {lang.name} text")
    for i, it in enumerate(voiced):
        update(f"Synthesizing speech {i + 1}/{len(voiced)}", 0.90 + 0.08 * i / len(voiced))
        audio, sr = Tts.synth(it["translated"], lang)
        if sr != sr_out:
            raise RuntimeError(f"Unexpected TTS sample rate {sr}")
        nxt = voiced[i + 1]["start"] if i + 1 < len(voiced) else dur
        audio = fit_to_slot(audio, sr, nxt - it["start"], work / f"fit{i}")
        pos = max(it["start"], cursor)          # never overlap previous speech
        placed.append((int(pos * sr_out), audio))
        cursor = pos + len(audio) / sr_out
        it["dub_start"] = round(pos, 2)

    update("Merging video", 0.98)
    # as long as the video, or longer if the last sentence needs it
    length = max([int(dur * sr_out), *(a + len(audio) for a, audio in placed)])
    track = np.zeros(length, dtype=np.float32)
    for a, audio in placed:
        track[a:a + len(audio)] = audio
    dub = work / "dub.wav"
    peak = float(np.abs(track).max()) or 1.0
    wavfile.write(dub, sr_out, (track / peak * 0.9).astype(np.float32))
    extra = length / sr_out - dur
    mux(video, dub, out, hold=extra if extra > 0.1 else 0.0)
    return [{"start": round(i["start"], 2), "end": round(i["end"], 2), "text": i["text"],
             "translated": i["translated"], "skipped": i.get("skipped", False)} for i in items if i["text"]]
