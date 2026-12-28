import { useId, useState, type ComponentProps, type ReactNode } from "react";
import { EyeIcon, EyeSlashIcon } from "@phosphor-icons/react";

type InputProps = ComponentProps<"input"> & {
  label: string;
  error?: string;
  hint?: string;
  leading?: ReactNode;
  trailing?: ReactNode;
};

export function Input({
  label,
  error,
  hint,
  leading,
  trailing,
  id,
  className = "",
  "aria-describedby": describedBy,
  ...props
}: InputProps) {
  const generatedId = useId();
  const inputId = id ?? generatedId;
  const messageId = `${inputId}-message`;
  const description = [describedBy, (error || hint) && messageId].filter(Boolean).join(" ");

  return (
    <div className={`ui-field ${className}`}>
      <label htmlFor={inputId}>{label}</label>
      <div className="ui-input-shell" data-invalid={error ? "true" : undefined}>
        {leading && <span className="ui-input-leading" aria-hidden="true">{leading}</span>}
        <input
          {...props}
          id={inputId}
          aria-invalid={error ? true : undefined}
          aria-describedby={description || undefined}
        />
        {trailing}
      </div>
      {(error || hint) && (
        <span id={messageId} className={error ? "ui-field-error" : "ui-field-hint"}>
          {error || hint}
        </span>
      )}
    </div>
  );
}

export function PasswordInput(props: Omit<InputProps, "type" | "trailing">) {
  const [visible, setVisible] = useState(false);
  return (
    <Input
      {...props}
      type={visible ? "text" : "password"}
      trailing={
        <button
          type="button"
          className="ui-icon-button"
          aria-label={visible ? "Hide password" : "Show password"}
          disabled={props.disabled}
          onClick={() => setVisible(!visible)}
        >
          {visible ? <EyeSlashIcon aria-hidden="true" /> : <EyeIcon aria-hidden="true" />}
        </button>
      }
    />
  );
}
