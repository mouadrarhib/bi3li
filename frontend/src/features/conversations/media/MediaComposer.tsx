import { FileIcon, MicrophoneIcon, PaperclipIcon, StopIcon, XIcon } from "@phosphor-icons/react";
import { useEffect, useRef, useState } from "react";
import { Button } from "../../../components/ui/Button";
import type { MediaSendResult } from "../useOutbox";
import { AudioPlayer } from "./AudioPlayer";
import { acceptedFiles, clock, fileSize, prepareFile, type MediaDraft } from "./formats";
import { useVoiceRecorder } from "./useVoiceRecorder";

type Preview = { media: MediaDraft; url: string };

function MediaPreview({
  media, url, progress, sending, sendError, send, close,
}: Preview & {
  progress?: number; sending?: boolean; sendError?: string;
  send: (media: MediaDraft, caption: string) => Promise<MediaSendResult>;
  close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const submission = useRef(false);
  const [caption, setCaption] = useState("");
  const [failed, setFailed] = useState(false);
  const [previewError, setPreviewError] = useState(false);
  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
  }, []);

  async function submit() {
    if (submission.current || sending) return;
    submission.current = true;
    setFailed(false);
    try {
      const result = await send(media, caption.trim());
      if (result === "failed") setFailed(true);
      else dialog.current?.close();
    } finally {
      submission.current = false;
    }
  }

  return (
    <dialog className="inbox-media-dialog" ref={dialog} aria-labelledby="inbox-media-title"
      onClose={close} onCancel={(event) => { if (submission.current) event.preventDefault(); }}>
      <header className="inbox-media-dialog-head">
        <h2 id="inbox-media-title">{media.voice ? "Review voice note" : "Review attachment"}</h2>
        <button type="button" className="ui-icon-button inbox-media-control" disabled={sending}
          aria-label="Close attachment preview" onClick={() => dialog.current?.close()}>
          <XIcon size={22} />
        </button>
      </header>
      <div className="inbox-media-dialog-body">
        <div className="inbox-file-card">
          <FileIcon size={21} aria-hidden="true" />
          <div><strong dir="auto">{media.file.name}</strong><small>{fileSize(media.file.size)}</small></div>
        </div>
        {previewError ? <p role="status">This browser can’t preview the file.</p>
          : media.kind === "image" ? <img src={url} alt={media.file.name} onError={() => setPreviewError(true)} />
          : media.kind === "video" ? <video src={url} controls playsInline preload="metadata"
              aria-label="Video preview" onError={() => setPreviewError(true)} />
          : media.kind === "audio" ? <AudioPlayer url={url} name="Audio preview" onError={() => setPreviewError(true)} />
          : null}
        {media.kind !== "audio" && (
          <label className="inbox-media-caption">Caption <small>(optional)</small>
            <textarea rows={2} value={caption} maxLength={1024} dir="auto" disabled={sending}
              onChange={(event) => setCaption(event.target.value)} />
          </label>
        )}
        {sending && (
          <div className="inbox-upload-progress">
            <span role="status">{progress === 1
              ? media.voice ? "Preparing and sending voice note…" : "Sending to WhatsApp…"
              : "Uploading attachment…"}</span>
            <progress aria-label="Upload progress" max={1} value={progress} />
          </div>
        )}
        {failed && <p className="inbox-media-feedback" role="alert">{sendError || "Couldn’t send the attachment."}</p>}
      </div>
      <footer className="inbox-media-dialog-actions">
        <Button variant="secondary" disabled={sending} onClick={() => dialog.current?.close()}>Cancel</Button>
        <Button disabled={sending} onClick={() => void submit()}>
          {failed ? "Retry send" : media.voice ? "Send voice note" : "Send attachment"}
        </Button>
      </footer>
    </dialog>
  );
}

export function MediaComposer({
  disabled, progress, sending, sendError, send, onRecording,
}: {
  disabled: boolean; progress?: number; sending?: boolean; sendError?: string;
  send: (media: MediaDraft, caption: string) => Promise<MediaSendResult>;
  onRecording: (active: boolean) => void;
}) {
  const picker = useRef<HTMLInputElement>(null);
  const objectUrl = useRef<string | null>(null);
  const [preview, setPreview] = useState<Preview>();
  const [error, setError] = useState<string>();
  const recorder = useVoiceRecorder(
    (file) => choose(file, true),
    (message) => setError(message),
  );
  const recording = recorder.phase !== "idle";

  useEffect(() => () => {
    if (objectUrl.current) URL.revokeObjectURL(objectUrl.current);
  }, []);
  useEffect(() => {
    onRecording(recording);
  }, [onRecording, recording]);

  function closePreview() {
    if (objectUrl.current) URL.revokeObjectURL(objectUrl.current);
    objectUrl.current = null;
    setPreview(undefined);
  }

  function choose(file: File, voice = false) {
    try {
      const media = prepareFile(file, voice);
      if (objectUrl.current) URL.revokeObjectURL(objectUrl.current);
      const url = URL.createObjectURL(media.file);
      objectUrl.current = url;
      setPreview({ media, url });
      setError(undefined);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Couldn’t open that attachment.");
    }
  }

  return (
    <>
      <div className="inbox-media-tools" data-recording={recording}>
        {recording ? (
          <>
            <span className="inbox-record-status">
              <span aria-hidden="true" />
              {recorder.phase === "permission" ? "Waiting for microphone"
                : recorder.phase === "finishing" ? "Preparing voice note" : "Recording"}
              {recorder.phase === "recording" && <time dir="ltr">{clock(recorder.seconds)}</time>}
            </span>
            <button type="button" className="ui-icon-button inbox-media-control" aria-label="Cancel recording"
              onClick={recorder.cancel}><XIcon size={21} /></button>
            {recorder.phase === "recording" && (
              <button type="button" className="ui-icon-button inbox-media-control" aria-label="Stop and preview recording"
                onClick={recorder.stop}><StopIcon size={21} weight="fill" /></button>
            )}
          </>
        ) : (
          <>
            <input ref={picker} type="file" accept={acceptedFiles} hidden onChange={(event) => {
              const file = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (file) choose(file);
            }} />
            <button type="button" className="ui-icon-button inbox-media-control" title="Attach file"
              aria-label="Attach file" disabled={disabled} onClick={() => picker.current?.click()}>
              <PaperclipIcon size={21} />
            </button>
            <button type="button" className="ui-icon-button inbox-media-control" title="Record voice note"
              aria-label="Record voice note" disabled={disabled}
              onClick={() => { setError(undefined); void recorder.start(); }}>
              <MicrophoneIcon size={21} />
            </button>
          </>
        )}
      </div>
      {error && <p className="inbox-media-feedback" role="alert">{error}</p>}
      {preview && <MediaPreview {...preview} progress={progress} sending={sending}
        sendError={sendError} send={send} close={closePreview} />}
    </>
  );
}
