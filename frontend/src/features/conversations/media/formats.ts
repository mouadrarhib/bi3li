const formats = {
  "image/jpeg": { kind: "image", max: 5, extensions: [".jpg", ".jpeg"] },
  "image/png": { kind: "image", max: 5, extensions: [".png"] },
  "application/pdf": { kind: "document", max: 100, extensions: [".pdf"] },
  "audio/mpeg": { kind: "audio", max: 16, extensions: [".mp3"] },
  "audio/ogg": { kind: "audio", max: 16, extensions: [".ogg", ".opus"] },
  "video/mp4": { kind: "video", max: 16, extensions: [".mp4"] },
} as const;

export type MediaKind = typeof formats[keyof typeof formats]["kind"];
export type MediaDraft = { file: File; kind: MediaKind; voice: boolean };
export const maxVoiceBytes = formats["audio/ogg"].max * 1_000_000;
const recordingFormats = new Map(Object.entries({
  "audio/webm": { mime: "audio/webm", suffix: ".webm" },
  "video/webm": { mime: "audio/webm", suffix: ".webm" },
  "audio/mp4": { mime: "audio/mp4", suffix: ".m4a" },
  "video/mp4": { mime: "audio/mp4", suffix: ".m4a" },
  "audio/m4a": { mime: "audio/mp4", suffix: ".m4a" },
  "audio/x-m4a": { mime: "audio/mp4", suffix: ".m4a" },
  "audio/ogg": { mime: "audio/ogg", suffix: ".ogg" },
  "application/ogg": { mime: "audio/ogg", suffix: ".ogg" },
}));

export function recordingFormat(mime: string) {
  return recordingFormats.get(mime.split(";", 1)[0].trim().toLowerCase());
}

export const acceptedFiles = Object.entries(formats).flatMap(
  ([type, { extensions }]) => [type, ...extensions],
).join(",");

export function prepareFile(file: File, voice = false): MediaDraft {
  const type = file.type.split(";", 1)[0].toLowerCase();
  const name = file.name.toLowerCase();
  if (voice) {
    const format = recordingFormat(file.type);
    if (!format) throw new Error("This browser did not record a supported audio format.");
    if (!file.size || file.size > maxVoiceBytes) {
      throw new Error("Record a nonempty voice note no larger than 16 MB.");
    }
    return { file, kind: "audio", voice: true };
  }
  const match = Object.entries(formats).find(([mime]) => mime === type)
    ?? Object.entries(formats).find(([, spec]) => spec.extensions.some((ext) => name.endsWith(ext)));
  if (!match) {
    throw new Error("Choose a JPEG, PNG, PDF, MP3, OGG/Opus, or MP4 file.");
  }
  const [mime, spec] = match;
  if (!file.size || file.size > spec.max * 1_000_000) {
    throw new Error(`Choose a nonempty file no larger than ${spec.max} MB.`);
  }
  // Some pickers report generic MIME types. The API still validates the actual file.
  const normalized = type === mime ? file
    : new File([file], file.name, { type: mime, lastModified: file.lastModified });
  return { file: normalized, kind: spec.kind, voice };
}

export function fileSize(bytes: number) {
  if (bytes < 1000) return `${bytes} B`;
  const units = bytes < 1_000_000 ? "KB" : "MB";
  const size = bytes / (units === "KB" ? 1000 : 1_000_000);
  return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(size)} ${units}`;
}

export function clock(seconds: number) {
  const whole = Number.isFinite(seconds) ? Math.max(0, Math.floor(seconds)) : 0;
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}
