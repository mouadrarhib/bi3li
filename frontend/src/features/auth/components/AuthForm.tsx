import {
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import { ArrowRightIcon } from "@phosphor-icons/react";
import { Button } from "../../../components/ui/Button";
import { Alert } from "../../../components/ui/Feedback";
import { useAuthAction } from "../hooks/useAuthAction";

type FieldErrors = Partial<Record<string, string>>;

export function AuthForm({
  action,
  onSubmit,
  validate,
  children,
}: {
  action: string;
  onSubmit: (data: FormData) => Promise<void>;
  validate: (data: FormData) => FieldErrors;
  children: (errors: FieldErrors) => ReactNode;
}) {
  const [errors, setErrors] = useState<FieldErrors>({});
  const { busy, error, run } = useAuthAction();

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const fieldErrors = validate(data);
    setErrors(fieldErrors);
    const firstError = Object.keys(fieldErrors)[0];
    if (firstError) {
      const field = form.elements.namedItem(firstError);
      if (field instanceof HTMLElement) field.focus();
      return;
    }

    void run(() => onSubmit(data));
  }

  return (
    <form className="auth-form" noValidate onSubmit={submit}>
      {error && <Alert title="Couldn’t continue" tone="error">{error}</Alert>}
      <fieldset className="auth-form" disabled={busy} aria-busy={busy || undefined}>
        {children(errors)}
      </fieldset>
      <Button type="submit" loading={busy} loadingLabel="Continuing…">
        {action} <ArrowRightIcon className="auth-direction-icon" aria-hidden="true" />
      </Button>
      <span className="ui-visually-hidden" role="status">{busy ? "Submitting" : ""}</span>
    </form>
  );
}
