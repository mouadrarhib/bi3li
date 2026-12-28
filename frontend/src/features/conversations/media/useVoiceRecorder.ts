import { useEffect, useRef, useState } from "react";
import { maxVoiceBytes, recordingFormat } from "./formats";

const formats = [
  "audio/ogg;codecs=opus", "audio/webm;codecs=opus", "audio/mp4;codecs=mp4a.40.2",
  "audio/ogg", "audio/webm", "audio/mp4",
];
const maxSeconds = 300;

type Capture = {
  stream: MediaStream;
  recorder: MediaRecorder;
  timer: number;
};

function release(capture: Capture) {
  window.clearInterval(capture.timer);
  capture.recorder.ondataavailable = capture.recorder.onstop = capture.recorder.onerror = null;
  capture.stream.getTracks().forEach((track) => track.stop());
}

function makeRecorder(stream: MediaStream, supported: string[]) {
  for (const mimeType of supported) {
    try {
      return new MediaRecorder(stream, { mimeType, audioBitsPerSecond: 48_000 });
    } catch (error) {
      if (!(error instanceof DOMException && error.name === "NotSupportedError")) throw error;
    }
  }
  return new MediaRecorder(stream);
}

export function useVoiceRecorder(onReady: (file: File) => void, onError: (message: string) => void) {
  const [phase, setPhase] = useState<"idle" | "permission" | "recording" | "finishing">("idle");
  const [seconds, setSeconds] = useState(0);
  const request = useRef(0);
  const session = useRef<Capture | null>(null);

  function discard() {
    request.current += 1;
    const capture = session.current;
    session.current = null;
    if (!capture) return;
    try {
      if (capture.recorder.state !== "inactive") capture.recorder.stop();
    } finally {
      release(capture);
    }
  }

  useEffect(() => () => {
    discard();
  }, []);

  function cancel() {
    discard();
    setPhase("idle");
  }

  function stop() {
    const capture = session.current;
    if (!capture || capture.recorder.state !== "recording") return;
    setPhase("finishing");
    window.clearInterval(capture.timer);
    capture.recorder.stop();
  }

  async function start() {
    if (!window.isSecureContext || typeof navigator.mediaDevices?.getUserMedia !== "function") {
      onError("Microphone recording needs HTTPS or localhost and a browser with microphone support.");
      return;
    }
    if (typeof MediaRecorder === "undefined") {
      onError("This browser can’t record audio. Attach an existing audio file instead.");
      return;
    }
    const supported = formats.filter((mime) => MediaRecorder.isTypeSupported?.(mime));
    const generation = ++request.current;
    setPhase("permission");
    setSeconds(0);
    let stream: MediaStream | undefined;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: { ideal: 1 } } });
      if (request.current !== generation) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      const recorder = makeRecorder(stream, supported);
      const capture: Capture = { stream, recorder, timer: 0 };
      session.current = capture;
      const chunks: Blob[] = [];
      let bytes = 0;
      recorder.ondataavailable = ({ data }) => {
        if (!data.size) return;
        bytes += data.size;
        if (bytes > maxVoiceBytes) {
          cancel();
          onError("Recording exceeded the 16 MB voice note limit.");
        } else {
          chunks.push(data);
        }
      };
      recorder.onstop = () => {
        if (session.current !== capture) return;
        release(capture);
        session.current = null;
        setPhase("idle");
        if (!bytes) {
          onError("Nothing was recorded. Try again.");
          return;
        }
        const format = recordingFormat(chunks[0]?.type ?? "") ?? recordingFormat(recorder.mimeType);
        if (!format) {
          onError("This browser recorded an unsupported format. Attach an existing audio file instead.");
          return;
        }
        onReady(new File(chunks, `voice-note${format.suffix}`, { type: format.mime }));
      };
      recorder.onerror = () => {
        cancel();
        onError("Recording stopped unexpectedly. Try again.");
      };
      recorder.start(500);
      const startedAt = performance.now();
      capture.timer = window.setInterval(() => {
        const elapsed = Math.floor((performance.now() - startedAt) / 1000);
        setSeconds(Math.min(elapsed, maxSeconds));
        if (elapsed >= maxSeconds) stop();
      }, 250);
      setPhase("recording");
    } catch (error) {
      if (request.current !== generation) {
        stream?.getTracks().forEach((track) => track.stop());
        return;
      }
      if (session.current) discard();
      else stream?.getTracks().forEach((track) => track.stop());
      setPhase("idle");
      const name = error instanceof DOMException ? error.name : "";
      onError(name === "NotAllowedError"
        ? "Microphone access was denied. Allow it in your browser settings to record."
        : name === "NotFoundError" ? "No microphone was found."
          : "Couldn’t start recording. Check your microphone and try again.");
    }
  }

  return { phase, seconds, start, stop, cancel };
}
