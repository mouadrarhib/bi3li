import { PauseIcon, PlayIcon } from "@phosphor-icons/react";
import { memo, useEffect, useRef, useState } from "react";
import { clock } from "./formats";

const bars = 48;
const speeds = [1, 1.25, 1.5, 2];

function waveform(buffer: AudioBuffer) {
  const samples = buffer.getChannelData(0);
  const peaks = Array.from({ length: bars }, (_, index) => {
    const start = Math.floor(index * samples.length / bars);
    const end = Math.floor((index + 1) * samples.length / bars);
    const stride = Math.max(1, Math.floor((end - start) / 300));
    let peak = 0;
    for (let offset = start; offset < end; offset += stride) {
      peak = Math.max(peak, Math.abs(samples[offset]));
    }
    return peak;
  });
  const max = Math.max(.01, ...peaks);
  return peaks.map((peak) => Math.max(2, 24 * peak / max));
}

export const AudioPlayer = memo(function AudioPlayer({
  url, name, onError, showWaveform = true,
}: { url: string; name: string; onError: () => void; showWaveform?: boolean }) {
  const audio = useRef<HTMLAudioElement>(null);
  const waveRequest = useRef<AbortController | null>(null);
  const [peaks, setPeaks] = useState<number[]>([]);
  const [playing, setPlaying] = useState(false);
  const [duration, setDuration] = useState(0);
  const [position, setPosition] = useState(0);
  const [speed, setSpeed] = useState(1);
  const [waiting, setWaiting] = useState(false);

  useEffect(() => {
    const player = audio.current;
    return () => {
      player?.pause();
      waveRequest.current?.abort();
      waveRequest.current = null;
    };
  }, [url]);

  async function loadWaveform() {
    if (waveRequest.current || typeof AudioContext !== "function") return;
    const controller = new AbortController();
    waveRequest.current = controller;
    let context: AudioContext | undefined;
    try {
      const response = await fetch(url, {
        signal: controller.signal, credentials: "same-origin", mode: "same-origin", redirect: "error",
      });
      if (!response.ok) return;
      const raw = await response.arrayBuffer();
      if (controller.signal.aborted) return;
      context = new AudioContext();
      const decoded = await context.decodeAudioData(raw);
      if (!controller.signal.aborted) {
        setPeaks(waveform(decoded));
        setDuration((value) => value || decoded.duration);
      }
    } catch {
      // Browsers may support playback without exposing this codec to Web Audio.
    } finally {
      if (context && context.state !== "closed") void context.close().catch(() => undefined);
    }
  }

  function toggle() {
    const player = audio.current;
    if (!player) return;
    if (!player.paused) {
      player.pause();
      return;
    }
    setWaiting(true);
    void player.play().then(() => {
      if (player.isConnected && showWaveform) return loadWaveform();
    }).catch((error: unknown) => {
      if (!player.isConnected) return;
      setWaiting(false);
      if (!(error instanceof DOMException && error.name === "AbortError")) onError();
    });
  }

  function cycleSpeed() {
    const next = speeds[(speeds.indexOf(speed) + 1) % speeds.length];
    if (audio.current) audio.current.playbackRate = next;
    setSpeed(next);
  }

  return (
    <div className="inbox-audio" aria-label={name}>
      <audio ref={audio} src={url} preload="none"
        onPlay={() => setPlaying(true)} onPause={() => { setPlaying(false); setWaiting(false); }}
        onEnded={() => setPlaying(false)} onError={onError}
        onWaiting={() => setWaiting(true)} onPlaying={() => setWaiting(false)}
        onTimeUpdate={(event) => setPosition(event.currentTarget.currentTime)}
        onDurationChange={(event) => {
          const value = event.currentTarget.duration;
          if (Number.isFinite(value)) setDuration(value);
        }}
      />
      <button type="button" className="ui-icon-button inbox-media-control" onClick={toggle}
        aria-label={playing ? "Pause audio" : "Play audio"} aria-busy={waiting || undefined}>
        {playing ? <PauseIcon size={22} weight="fill" /> : <PlayIcon size={22} weight="fill" />}
      </button>
      <div className="inbox-audio-track">
        {peaks.length > 0 && (
          <svg viewBox={`0 0 ${bars * 3} 26`} preserveAspectRatio="none" aria-hidden="true">
            {peaks.map((height, index) => (
              <line key={index} x1={index * 3 + 1} x2={index * 3 + 1}
                y1={13 - height / 2} y2={13 + height / 2}
                data-played={duration > 0 && index / bars < position / duration} />
            ))}
          </svg>
        )}
        <input aria-label="Audio position" aria-valuetext={`${clock(position)} of ${clock(duration)}`}
          type="range" min={0} max={duration || 1} step={.1} value={Math.min(position, duration)}
          disabled={!duration}
          onChange={(event) => {
            if (audio.current) audio.current.currentTime = Number(event.target.value);
            setPosition(Number(event.target.value));
          }}
        />
        <small dir="ltr">{clock(position)} / {duration ? clock(duration) : "–:––"}</small>
      </div>
      <button type="button" className="ui-icon-button inbox-media-control inbox-audio-speed"
        aria-label={`Playback speed ${speed} times; change speed`} onClick={cycleSpeed}>{speed}×</button>
    </div>
  );
});
