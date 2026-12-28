import { CaretDownIcon, CheckIcon, CopySimpleIcon, WarningCircleIcon } from "@phosphor-icons/react";
import { useId, useMemo, useState } from "react";
import { Button } from "../../../components/ui/Button";
import { Spinner } from "../../../components/ui/Spinner";
import type { AttachmentTranscription } from "../api";

const languages = new Map([["arabic", "ar"], ["darija", "ary"], ["french", "fr"]]);
const graphemes = typeof Intl.Segmenter === "function" ? new Intl.Segmenter() : undefined;
const previewLength = 120;

function previewText(text: string) {
  const compact = text.trim().replace(/\s+/gu, " ");
  const characters = graphemes
    ? Array.from(graphemes.segment(compact), ({ segment }) => segment)
    : Array.from(compact);
  if (characters.length <= previewLength) return compact;
  const start = characters.slice(0, previewLength).join("");
  const endOfWord = characters[previewLength] === " " ? start : start.replace(/\s+\S*$/u, "");
  return `${(endOfWord || start).trimEnd()}…`;
}

function TranscriptText({ text, lang }: { text: string; lang?: string }) {
  const id = useId();
  const preview = useMemo(() => previewText(text), [text]);
  const hasPreview = preview !== text;
  const [expanded, setExpanded] = useState(!hasPreview);
  const [copyState, setCopyState] = useState<"copied" | "failed">();
  const disclosure = hasPreview
    ? expanded ? "Show less" : "Show more"
    : expanded ? "Hide transcript" : "Show transcript";

  async function copyTranscript() {
    try {
      await navigator.clipboard.writeText(text);
      setCopyState("copied");
    } catch {
      setExpanded(true);
      setCopyState("failed");
    }
  }

  return (
    <>
      <p className="inbox-transcript-text" id={id} dir="auto" lang={lang} hidden={!expanded && !hasPreview}>
        {expanded ? text : preview}
      </p>
      <div className="inbox-transcript-actions">
        <Button variant="quiet" className="inbox-transcript-toggle" aria-controls={id}
          aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {disclosure} <CaretDownIcon aria-hidden="true" />
        </Button>
        <button type="button" className="ui-icon-button inbox-transcript-copy" aria-label="Copy transcript"
          title={copyState === "copied" ? "Copied" : "Copy transcript"} onClick={() => void copyTranscript()}>
          {copyState === "copied" ? <CheckIcon aria-hidden="true" /> : <CopySimpleIcon aria-hidden="true" />}
        </button>
      </div>
      <div role="status" className={copyState === "failed" ? "inbox-transcript-status" : "ui-visually-hidden"}>
        {copyState === "failed" ? "Couldn’t copy. Select the transcript to copy it manually."
          : copyState === "copied" ? "Transcript copied." : null}
      </div>
    </>
  );
}

export function Transcript({ transcription }: { transcription: AttachmentTranscription }) {
  const { status, text, language } = transcription;
  const pending = status === "pending" || status === "processing";
  const failed = status === "failed";
  const showText = status === "completed" && Boolean(text?.trim());
  const statusText = pending ? "Transcribing voice note…"
    : failed ? "Transcript unavailable"
    : showText ? "Transcript ready" : "No speech transcribed";

  return (
    <div className="inbox-transcript">
      <div role="status" className={showText ? "ui-visually-hidden" : "inbox-transcript-status"}>
        {pending && <Spinner />}
        {failed && <WarningCircleIcon className="inbox-transcript-warning" aria-hidden="true" />}
        <span>{statusText}</span>
      </div>
      {showText && text && <TranscriptText text={text} lang={languages.get(language?.toLowerCase() ?? "")} />}
    </div>
  );
}
