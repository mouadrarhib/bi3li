import { Link, type LinkProps } from "react-router";
import { useAuth } from "../hooks/authContext";

export function AuthLink({ onClick, ...props }: LinkProps) {
  const { submitting, isSubmitting } = useAuth();

  return (
    <Link
      {...props}
      aria-disabled={submitting || undefined}
      onClick={(event) => {
        if (isSubmitting()) {
          event.preventDefault();
          return;
        }

        if (event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
          onClick?.(event);
        }
      }}
    />
  );
}
