import { DownloadSimpleIcon, XIcon } from "@phosphor-icons/react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "../../../components/ui/Button";
import { attachmentUrl, type Attachment } from "../api";

function PreviewImage({ attachment, name }: { attachment: Attachment; name: string }) {
  const [error, setError] = useState(false);
  if (attachment.availability !== "available" || error) {
    return <div className="inbox-image-viewer-message">
      <p role="status">{error ? "Couldn’t open the image." : attachment.availability === "pending"
        ? "Preparing image…" : "Image unavailable"}</p>
      {error && <a className="ui-button ui-button--secondary" href={attachmentUrl(attachment.id, true)} download>
        <DownloadSimpleIcon size={19} aria-hidden="true" /> Download image
      </a>}
    </div>;
  }
  return <img src={attachmentUrl(attachment.id)} alt={name} onError={() => setError(true)} />;
}

export function ImageViewer({ attachment, close, navigation, details }: {
  attachment: Attachment; close: () => void;
  navigation?: { index: number; total: number; move: (offset: number) => void };
  details?: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const name = attachment.name || "Image attachment";
  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
  }, []);

  return (
    <dialog ref={dialog} className="inbox-image-viewer" aria-label={navigation ? "Photo album" : "Image preview"}
      onClose={close} onKeyDown={(event) => {
        if (!navigation || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
        event.preventDefault();
        const forward = getComputedStyle(event.currentTarget).direction === "rtl" ? "ArrowLeft" : "ArrowRight";
        navigation.move(event.key === forward ? 1 : -1);
      }}>
      <header>
        <span dir="auto">{name}</span>
        <button type="button" className="ui-icon-button inbox-media-control" aria-label="Close image preview"
          onClick={() => dialog.current?.close()}>
          <XIcon size={23} />
        </button>
      </header>
      <PreviewImage key={attachment.id} attachment={attachment} name={name} />
      {navigation && <footer className="inbox-image-viewer-nav">
        <div className="inbox-image-viewer-details" role="status">
          <span>Photo {navigation.index + 1} of {navigation.total}</span>
          {details}
        </div>
        <Button variant="secondary" disabled={navigation.index === 0} onClick={() => navigation.move(-1)}>Previous</Button>
        <Button variant="secondary" disabled={navigation.index === navigation.total - 1}
          onClick={() => navigation.move(1)}>Next</Button>
      </footer>}
    </dialog>
  );
}
