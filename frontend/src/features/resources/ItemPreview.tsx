import { DownloadSimpleIcon, FilePdfIcon } from "@phosphor-icons/react";
import { useState } from "react";
import { Button } from "../../components/ui/Button";
import { AudioPlayer } from "../conversations/media/AudioPlayer";
import { fileSize } from "../conversations/media/formats";
import { itemUrl, type Item } from "./api";
import { contentLanguage, ItemBadges } from "./LibraryControls";
import { LibraryDialog } from "./LibraryDialog";
import "../conversations/media/media.css";

export function PreviewMedia({ kind, url, name }: {
  kind: "audio" | "photo" | "video"; url: string; name: string;
}) {
  const [failed, setFailed] = useState(false);
  if (failed) return <div className="library-preview-error">
    <p role="status">This browser couldn’t load or play the preview.</p>
    <Button variant="secondary" onClick={() => setFailed(false)}>Retry preview</Button>
  </div>;
  const fail = () => setFailed(true);
  if (kind === "audio") return <AudioPlayer url={url} name={name} onError={fail} />;
  if (kind === "photo") return <img className="library-preview-image" src={url} alt={name} onError={fail} />;
  return <video className="library-preview-video" src={url} aria-label={name}
    controls playsInline preload="metadata" onError={fail} />;
}

export function ItemPreview({ item, close }: { item: Item; close: () => void }) {
  const name = item.title || item.filename || "Text item";
  return <LibraryDialog title={name} close={close}>
    <div className="library-dialog-body">
      <ItemBadges kind={item.kind} language={item.language} visibility={item.visibility} />
      {item.kind === "text"
        ? <p className="library-preview-text" lang={contentLanguage(item.language)}
            dir={item.language === "darija" ? "rtl" : "auto"}>{item.text}</p>
        : item.kind === "document"
          ? <div className="library-document"><FilePdfIcon size={28} aria-hidden="true" />
            <div><strong dir="auto">{item.filename}</strong>
              <p>PDF{item.size_bytes === null ? "" : ` · ${fileSize(item.size_bytes)}`}</p></div></div>
          : <PreviewMedia kind={item.kind} url={itemUrl(item)} name={name} />}
    </div>
    <footer className="library-dialog-actions">
      <a className="ui-button ui-button--secondary" href={itemUrl(item, true)} download>
        <DownloadSimpleIcon size={19} aria-hidden="true" /> Download {item.kind === "document" ? "PDF" : "item"}
      </a>
    </footer>
  </LibraryDialog>;
}
