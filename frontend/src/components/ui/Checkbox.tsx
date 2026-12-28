import type { ComponentProps } from "react";

type CheckboxProps = Omit<ComponentProps<"input">, "type"> & {
  label: string;
  hint?: string;
};

export function Checkbox({ label, hint, ...props }: CheckboxProps) {
  return (
    <label className="ui-checkbox">
      <input {...props} type="checkbox" />
      <span>
        <strong>{label}</strong>
        {hint && <span className="ui-field-hint">{hint}</span>}
      </span>
    </label>
  );
}
