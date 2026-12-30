import { MicrophoneIcon, StopIcon, XIcon } from "@phosphor-icons/react";
import { clock } from "./formats";
import type { useVoiceRecorder } from "./useVoiceRecorder";

export function VoiceCaptureControls({ recorder, disabled, onStart }: {
  recorder: ReturnType<typeof useVoiceRecorder>; disabled?: boolean; onStart: () => void;
}) {
  if (recorder.phase === "idle") {
    return <button type="button" className="ui-icon-button inbox-media-control" title="Record voice note"
      aria-label="Record voice note" disabled={disabled} onClick={onStart}>
      <MicrophoneIcon size={21} />
    </button>;
  }
  return <>
    <span className="inbox-record-status" role="status">
      <span aria-hidden="true" />
      {recorder.phase === "permission" ? "Waiting for microphone"
        : recorder.phase === "finishing" ? "Preparing voice note" : "Recording"}
      {recorder.phase === "recording" && <time dir="ltr" aria-hidden="true">{clock(recorder.seconds)}</time>}
    </span>
    <button type="button" className="ui-icon-button inbox-media-control" aria-label="Cancel recording"
      onClick={recorder.cancel}><XIcon size={21} /></button>
    {recorder.phase === "recording" && (
      <button type="button" className="ui-icon-button inbox-media-control" aria-label="Stop and preview recording"
        onClick={recorder.stop}><StopIcon size={21} weight="fill" /></button>
    )}
  </>;
}
