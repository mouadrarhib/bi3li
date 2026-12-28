import { UserIcon } from "@phosphor-icons/react";
import { initials } from "../../lib/initials";

export function ContactAvatar({ name }: { name?: string | null }) {
  return (
    <span className="inbox-avatar" aria-hidden="true">
      {name?.trim() ? initials(name) : <UserIcon size={20} weight="duotone" />}
    </span>
  );
}
