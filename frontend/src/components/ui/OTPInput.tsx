import { useId, useState } from "react";

const digitSets = ["٠١٢٣٤٥٦٧٨٩", "۰۱۲۳۴۵۶۷۸۹"];

function normalizeDigits(value: string) {
  return value
    .replace(/[٠-٩۰-۹]/g, (digit) => {
      const digits = digitSets.find((set) => set.includes(digit));
      return String(digits?.indexOf(digit));
    })
    .replace(/[^0-9]/g, "")
    .slice(0, 6);
}

type OTPInputProps = {
  name: string;
  label: string;
  error?: string;
};

export function OTPInput({ name, label, error }: OTPInputProps) {
  const id = useId();
  const [value, setValue] = useState("");
  const [selection, setSelection] = useState(0);

  return (
    <div className="ui-field">
      <label htmlFor={id}>{label}</label>
      <div className="ui-otp" dir="ltr" data-invalid={error ? "true" : undefined}>
        <input
          id={id}
          name={name}
          type="text"
          inputMode="numeric"
          autoComplete="one-time-code"
          value={value}
          required
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? `${id}-error` : undefined}
          onChange={(event) => {
            const digits = normalizeDigits(event.currentTarget.value);
            setValue(digits);
            setSelection(event.currentTarget.selectionStart ?? digits.length);
          }}
          onSelect={(event) => setSelection(event.currentTarget.selectionStart ?? value.length)}
        />
        {Array.from({ length: 6 }, (_, index) => (
          <span
            key={index}
            aria-hidden="true"
            className="ui-otp-slot"
            data-current={index === Math.min(selection, 5) ? "true" : undefined}
          >
            {value[index] ?? "–"}
          </span>
        ))}
      </div>
      {error && <span id={`${id}-error`} className="ui-field-error">{error}</span>}
    </div>
  );
}
