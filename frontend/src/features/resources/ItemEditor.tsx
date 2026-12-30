import { useEffect, useRef, useState } from "react";
import { Button } from "../../components/ui/Button";
import { acceptedFiles, fileSize, prepareFile, recordingFormat, type MediaDraft } from "../conversations/media/formats";
import { useVoiceRecorder } from "../conversations/media/useVoiceRecorder";
import { VoiceCaptureControls } from "../conversations/media/VoiceCaptureControls";
import {
  automaticUses, isOption, languages, saveText, updateItem, uploadItem, visibilities,
  type AutomaticUse, type Item, type Language,
} from "./api";
import { PreviewMedia } from "./ItemPreview";
import { contentLanguage, Options } from "./LibraryControls";
import { field, LibraryForm } from "./LibraryDialog";

export type ContentMode = "text" | "upload" | "record";
const maxPosition = 2_147_483_647;
type QueuedMedia = { id: number; media: MediaDraft };
const approvalOptions = {
  text: ["greeting", "information"], audio: ["presentation_audio"], photo: ["vehicle_photo"],
  document: ["information"], video: [],
} satisfies Record<Item["kind"], AutomaticUse[]>;

function DraftPreview({ draft, url }: { draft: MediaDraft; url: string }) {
  return <>
    <p dir="auto">{draft.file.name} · {fileSize(draft.file.size)}</p>
    {url && draft.kind !== "document" &&
      <PreviewMedia kind={draft.kind === "image" ? "photo" : draft.kind} url={url} name={draft.file.name} />}
  </>;
}

function libraryFile(file: File, voice: boolean) {
  const raw = file.type.split(";", 1)[0];
  const suffix = file.name.toLowerCase().split(".").pop();
  const format = suffix === "m4a" ? recordingFormat("audio/mp4")
    : suffix === "webm" ? recordingFormat("audio/webm") : recordingFormat(raw);
  if (voice || (format && (raw !== "video/mp4" || suffix === "m4a") && format.mime !== "audio/ogg")) {
    const normalized = format && file.type !== format.mime
      ? new File([file], file.name, { type: format.mime, lastModified: file.lastModified }) : file;
    return prepareFile(normalized, true);
  }
  return prepareFile(file);
}

export function ItemEditor({ resourceId, item, mode, position, changed, close }: {
  resourceId: string; item?: Item; mode: ContentMode; position: number;
  changed: () => void; close: () => void;
}) {
  const [drafts, setDrafts] = useState<QueuedMedia[]>([]);
  const [preview, setPreview] = useState<{ id: number; url: string }>();
  const [fileError, setFileError] = useState("");
  const [failedFile, setFailedFile] = useState<number>();
  const [savedCount, setSavedCount] = useState(0);
  const [firstPosition, setFirstPosition] = useState(String(item?.position ?? position));
  const [language, setLanguage] = useState<Language | null>(item?.language ?? null);
  const [text, setText] = useState(item?.text ?? "");
  const [automaticUse, setAutomaticUse] = useState<AutomaticUse | "">(item?.automatic_use ?? "");
  const [visibility, setVisibility] = useState(item?.visibility ?? "internal");
  const objectUrl = useRef<string | null>(null);
  const sequence = useRef(0);
  const isText = item ? item.kind === "text" : mode === "text";
  const needsFile = !item && !isText;
  useEffect(() => () => {
    if (objectUrl.current) URL.revokeObjectURL(objectUrl.current);
  }, []);

  function showPreview(draft?: QueuedMedia) {
    if (objectUrl.current) URL.revokeObjectURL(objectUrl.current);
    objectUrl.current = null;
    if (!draft || draft.media.kind === "document") {
      setPreview(undefined);
      return;
    }
    const url = URL.createObjectURL(draft.media.file);
    objectUrl.current = url;
    setPreview({ id: draft.id, url });
  }

  function choose(files: File[], voice = false) {
    if (!files.length) return;
    const added: QueuedMedia[] = [];
    const errors: string[] = [];
    for (const file of files) {
      try {
        added.push({ id: ++sequence.current, media: libraryFile(file, voice) });
      } catch (error) {
        errors.push(`${file.name}: ${error instanceof Error ? error.message : "Couldn’t open this file."}`);
      }
    }
    const firstError = errors[0] ?? "";
    setFileError(errors.length > 1 ? `${firstError} ${errors.length - 1} more files couldn’t be opened.` : firstError);
    if (!added.length) return;
    const next = voice ? added : [...drafts, ...added];
    setDrafts(next);
    showPreview(next.length === 1 ? next[0] : undefined);
  }

  function remove(draft: QueuedMedia) {
    if (preview?.id === draft.id) showPreview();
    setDrafts((current) => current.filter((entry) => entry.id !== draft.id));
    setFailedFile((current) => current === draft.id ? undefined : current);
  }

  async function saveFiles(
    values: { title: string | null; language: Language | null; visibility: keyof typeof visibilities; position: number },
    signal: AbortSignal, progress: (value: number) => void,
  ) {
    let saved = 0;
    setFailedFile(undefined);
    try {
      for (const [index, draft] of drafts.entries()) {
        const filePosition = values.position + index;
        try {
          await uploadItem(resourceId, draft.media.file, { ...values, position: filePosition }, signal,
            (value) => progress((index + value) / drafts.length));
        } catch (error) {
          if (!signal.aborted) setFailedFile(draft.id);
          throw error;
        }
        if (signal.aborted) return;
        saved += 1;
        remove(draft);
        setSavedCount((count) => count + 1);
        setFirstPosition(String(Math.min(filePosition + 1, maxPosition)));
      }
    } finally {
      if (saved && !signal.aborted) changed();
    }
  }

  const recorder = useVoiceRecorder((file) => choose([file], true), setFileError);
  const recording = recorder.phase !== "idle";

  return <LibraryForm title={item ? "Edit item" : isText ? "Add text" : mode === "record" ? "Record audio" : "Upload files"}
    action={drafts.length > 1 ? `Save ${drafts.length} files` : needsFile ? "Save media" : "Save item"}
    close={close} uploading={needsFile}
    disabled={recording || (needsFile && !drafts.length) || (isText && !text.trim())}
    submit={async (fields, signal, progress) => {
      const visibility = field(fields, "visibility");
      if (!isOption(visibility, visibilities)) return;
      const values = {
        title: field(fields, "title").trim() || null,
        language, visibility, position: Number(field(fields, "position")),
      };
      if (item) await updateItem(resourceId, item.id, {
        ...values, ...(isText ? { text } : {}),
        automatic_use: visibility === "customer_facing" && automaticUse ? automaticUse : null,
      }, signal);
      else if (isText) await saveText(resourceId, { ...values, text }, signal);
      else return saveFiles(values, signal, progress);
      if (!signal.aborted) changed();
    }}>
    {needsFile && mode === "upload" && (
      <label className="library-field">Files
        <input type="file" multiple accept={`${acceptedFiles},.m4a,.webm,audio/mp4,audio/webm`}
          onChange={(event) => {
            choose(Array.from(event.currentTarget.files ?? []));
            event.currentTarget.value = "";
          }} />
        <small>Select several files at once or add more in another selection. JPEG, PNG, MP3, Ogg, M4A, WebM audio, MP4 video, or PDF.</small>
      </label>
    )}
    {needsFile && mode === "record" && (
      <div className="library-record">
        <VoiceCaptureControls recorder={recorder} onStart={() => {
          setFileError("");
          void recorder.start();
        }} />
        {!recording && <span>{drafts.length ? "Record again" : "Use your microphone · up to 5 minutes"}</span>}
      </div>
    )}
    {fileError && <p className="library-error" role="alert">{fileError}</p>}
    {savedCount > 0 && <p role="status">{savedCount} {savedCount === 1 ? "file" : "files"} saved.</p>}
    {!recording && drafts.length > 0 && <ul className="library-upload-list" aria-label="Files to save">
      {drafts.map((draft) => <li key={draft.id}>
        {preview?.id === draft.id
          ? <DraftPreview draft={draft.media} url={preview.url} />
          : <p dir="auto">{draft.media.file.name} · {fileSize(draft.media.file.size)}</p>}
        {failedFile === draft.id && <small className="library-error">Upload didn’t complete. Check the error below.</small>}
        <div className="library-actions">
          {draft.media.kind !== "document" && (
            <Button variant="quiet" aria-expanded={preview?.id === draft.id}
              onClick={() => showPreview(preview?.id === draft.id ? undefined : draft)}>
              {preview?.id === draft.id ? "Hide preview" : "Preview"}
            </Button>
          )}
          <Button variant="quiet" aria-label={`Remove ${draft.media.file.name}`} onClick={() => remove(draft)}>
            Remove
          </Button>
        </div>
      </li>)}
    </ul>}
    <label className="library-field">{drafts.length > 1 ? "Shared title (optional)" : "Title (optional)"}
      <input name="title" dir="auto" maxLength={200} defaultValue={item?.title ?? ""} />
    </label>
    <div className="library-field-pair">
      <label className="library-field">Language
        <select value={language ?? ""} onChange={(event) => {
          const next = event.target.value;
          setLanguage(isOption(next, languages) ? next : null);
          setAutomaticUse("");
        }}>
          <option value="">Not specified</option><Options values={languages} />
        </select>
      </label>
      <label className="library-field">Visibility
        <select name="visibility" value={visibility} onChange={(event) => {
          const next = event.target.value;
          if (isOption(next, visibilities)) setVisibility(next);
          setAutomaticUse("");
        }}><Options values={visibilities} /></select>
      </label>
    </div>
    {isText && <label className="library-field">Text
      <textarea required maxLength={10000} rows={5} dir={language === "darija" ? "rtl" : "auto"}
        lang={contentLanguage(language)} value={text} onChange={(event) => {
          setText(event.target.value);
          setAutomaticUse("");
        }} />
    </label>}
    {item && visibility === "customer_facing" && approvalOptions[item.kind].length > 0 &&
      <label className="library-field">Approve for automatic sending
        <select value={automaticUse} onChange={(event) => {
          const next = event.target.value;
          setAutomaticUse(isOption(next, automaticUses) ? next : "");
        }}>
          <option value="">Manual sending only</option>
          {approvalOptions[item.kind].map((use) => <option key={use} value={use}>{automaticUses[use]}</option>)}
        </select>
        <small>Approve only customer-ready material that can be sent on its own. Exclude prices, offers and personalized financing.</small>
      </label>}
    <label className="library-field">{drafts.length > 1 ? "Starting position" : "Position"}
      <input name="position" type="number" min={0} max={maxPosition - Math.max(0, drafts.length - 1)} step={1} required
        value={firstPosition} onChange={(event) => setFirstPosition(event.currentTarget.value)} inputMode="numeric" />
      <small>{drafts.length > 1 ? "Files are saved in the order shown." : "Lower numbers appear first."}</small>
    </label>
  </LibraryForm>;
}
