"""Fetch a frozen human-speech sample for the local ASR quality evaluation."""

import argparse
import json
import tempfile
import wave
from array import array
from pathlib import Path
from shutil import copyfileobj
from urllib.parse import urlencode
from urllib.request import urlopen

DARIJA = "https://huggingface.co/datasets/abnajlae/darija-asr-benchmark-6speaker"
DARIJA_REV = "9ff812c51f18c42d659369a227141bdd157faf2e"
FRENCH_REV = "40ce77cb32a384e4d50a568e1ec39ac804019d33"
ARABIC_REV = "2f6e820abba8b5168b346c43479a324d8d37e35a"


def fetch(url: str) -> bytes:
    with urlopen(url, timeout=35) as response:
        return response.read()


def rows(dataset: str, config: str, split: str) -> list[dict]:
    query = urlencode({"dataset": dataset, "config": config, "split": split})
    return json.loads(fetch(f"https://datasets-server.huggingface.co/first-rows?{query}"))["rows"]


def main(directory: Path) -> None:
    from pyarrow import parquet

    directory.mkdir(mode=0o700, exist_ok=True)
    samples = []
    darija_rows = [json.loads(line) for line in fetch(
        f"{DARIJA}/raw/{DARIJA_REV}/benchmark.jsonl",
    ).splitlines()]
    speakers = list(dict.fromkeys(row["speaker_id"] for row in darija_rows))
    selections = {
        "darija": ("ans_d_1", "ans_d_3", "instr_d_1", "test_long_d_1", "test_long_d_7", "test_long_d_9"),
        "mixed": ("ans_m_1", "instr_m_1", "feel_m_1", "test_long_m_1", "test_long_m_3", "instr_m_1"),
    }
    for language, utterances in selections.items():
        for speaker, utterance in zip(speakers, utterances, strict=True):
            row = next(r for r in darija_rows if r["speaker_id"] == speaker and r["utterance_id"] == utterance)
            file = row["file_name"] + ".wav"
            url = f"{DARIJA}/resolve/{DARIJA_REV}/{row['audioPath']}"
            (directory / file).write_bytes(fetch(url))
            samples.append({"group": language, "file": file, "reference": row["ground_truth_arabic"],
                            "source_id": row["file_name"], "revision": DARIJA_REV})
    french = rows("PolyAI/minds14", "fr-FR", "train")
    for i in (0, 11, 23, 36, 52, 75):
        row = french[i]["row"]
        url = row["audio"][0]["src"]
        if FRENCH_REV not in url:
            raise ValueError("French dataset revision changed")
        file = f"french-{i}.wav"
        (directory / file).write_bytes(fetch(url))
        samples.append({"group": "french", "file": file, "reference": row["transcription"],
                        "source_id": row["path"], "revision": FRENCH_REV})
    url = ("https://huggingface.co/datasets/MBZUAI/ClArTTS/resolve/"
           f"{ARABIC_REV}/data/test-00000-of-00001.parquet")
    with tempfile.TemporaryFile() as archive, urlopen(url, timeout=60) as response:
        copyfileobj(response, archive)
        archive.seek(0)
        batch = next(parquet.ParquetFile(archive).iter_batches(batch_size=9))
        arabic = batch.to_pylist()
    for i in (0, 1, 3, 4, 6, 8):
        row = arabic[i]
        file = f"arabic-{i}.wav"
        pcm = array("h", (max(-32768, min(32767, round(sample * 32768))) for sample in row["audio"]))
        with wave.open(str(directory / file), "wb") as wav:
            wav.setparams((1, 2, row["sampling_rate"], 0, "NONE", "not compressed"))
            wav.writeframes(pcm.tobytes())
        samples.append({"group": "arabic", "file": file, "reference": row["text"],
                        "source_id": row["file"], "revision": ARABIC_REV})
    (directory / "manifest.json").write_text(json.dumps(samples, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    main(parser.parse_args().directory)
