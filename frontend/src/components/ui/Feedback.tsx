import type { ComponentProps, ReactNode } from "react";
import { CheckCircleIcon, InfoIcon, WarningCircleIcon, XIcon } from "@phosphor-icons/react";

export function Card({ className = "", ...props }: ComponentProps<"div">) {
  return <div className={`ui-card ${className}`} {...props} />;
}

type AlertProps = {
  title?: string;
  tone?: "info" | "error" | "notice";
  children: ReactNode;
};

export function Alert({ title, tone = "info", children }: AlertProps) {
  const Icon = tone === "error" ? WarningCircleIcon : InfoIcon;
  return (
    <div className={`ui-alert ui-alert--${tone}`} role={tone === "error" ? "alert" : undefined}>
      <Icon aria-hidden="true" size={20} />
      <div>{title && <strong>{title}</strong>}{children}</div>
    </div>
  );
}

export function Toast({
  message,
  tone = "success",
  onDismiss,
}: {
  message: string;
  tone?: "success" | "error";
  onDismiss: () => void;
}) {
  const Icon = tone === "error" ? WarningCircleIcon : CheckCircleIcon;
  return (
    <div className="ui-toast">
      <div role={tone === "error" ? "alert" : "status"}>
        <Icon aria-hidden="true" size={21} /> {message}
      </div>
      <button className="ui-icon-button" type="button" aria-label="Dismiss message" onClick={onDismiss}>
        <XIcon aria-hidden="true" />
      </button>
    </div>
  );
}
