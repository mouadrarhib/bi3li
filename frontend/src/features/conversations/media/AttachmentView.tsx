import { ArrowSquareOutIcon, DownloadSimpleIcon, FileIcon, XIcon } from "@phosphor-icons/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "../../../components/ui/Button";
import { attachmentUrl, type Attachment } from "../api";
import { AudioPlayer } from "./AudioPlayer";
import { Transcript } from "./Transcript";
import { fileSize } from "./formats";

function ImageViewer({ url, name, close }: { url: string; name: string; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
  }, []);

  return (
    <dialog ref={dialog} className="inbox-image-viewer" aria-label="Image preview" onClose={close}>
      <header>
        <span dir="auto">{name}</span>
        <button type="button" className="ui-icon-button inbox-media-control" aria-label="Close image preview"
          onClick={() => dialog.current?.close()}>
          <XIcon size={23} />
        </button>
      </header>
      {error ? <p role="alert">Couldn’t open the image.</p> : <img src={url} alt={name} onError={() => setError(true)} />}
    </dialog>
  );
}

export function AttachmentView({ attachment }: { attachment: Attachment }) {
  const { id, type, availability, bytes } = attachment;
  const name = attachment.name || `${type[0]?.toUpperCase() ?? ""}${type.slice(1)} attachment`;
  const url = attachmentUrl(id);
  const [expanded, setExpanded] = useState(false);
  const [failed, setFailed] = useState(false);
  const fail = useCallback(() => setFailed(true), []);

  return (
    <div className="inbox-media">
      {availability !== "available" || type === "document" ? (
        <div className="inbox-file-card">
          <FileIcon size={21} aria-hidden="true" />
          <div>
            <strong dir="auto">{name}</strong>
            <small>
              {availability === "pending" ? "Preparing attachment…"
                : availability === "unavailable" ? "Attachment unavailable"
                : bytes === null ? "PDF document" : fileSize(bytes)}
            </small>
          </div>
          {availability === "available" && (
            <a className="ui-icon-button inbox-media-control" href={attachmentUrl(id, true)}
              download aria-label={`Download ${name}`}><DownloadSimpleIcon size={21} /></a>
          )}
        </div>
      ) : failed ? (
        <div className="inbox-media-error">
          <span role="status">Couldn’t play or load this attachment.</span>
          <Button variant="quiet" onClick={() => setFailed(false)}>Retry</Button>
          <a href={attachmentUrl(id, true)} download>Download file</a>
        </div>
      ) : type === "image" ? (
        <button className="inbox-image-button" type="button" onClick={() => setExpanded(true)}
          aria-label={`View ${name} full screen`}>
          <img src={url} alt={name} loading="lazy" decoding="async" onError={fail} />
          <span className="inbox-image-expand"><ArrowSquareOutIcon size={18} aria-hidden="true" /></span>
        </button>
      ) : type === "video" ? (
        <video className="inbox-media-video" src={url} controls playsInline preload="none"
          aria-label={name} onError={fail} />
      ) : type === "audio" ? (
        <AudioPlayer url={url} name={name} onError={fail} />
      ) : <a href={attachmentUrl(id, true)} download>Download {name}</a>}
      {type === "audio" && attachment.transcription && <Transcript transcription={attachment.transcription} />}
      {expanded && <ImageViewer url={url} name={name} close={() => setExpanded(false)} />}
    </div>
  );
}
