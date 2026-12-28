export function Spinner({ label }: { label?: string }) {
  return (
    <span className="ui-spinner" role={label ? "status" : undefined} aria-hidden={!label}>
      <span className="ui-spinner-ring" aria-hidden="true" />
      {label && <span className="ui-visually-hidden">{label}</span>}
    </span>
  );
}
