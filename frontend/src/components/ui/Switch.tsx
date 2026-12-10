export function Switch({
  checked,
  onChange,
  label,
  disabled = false,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label?: string;
  disabled?: boolean;
}) {
  return (
    <label className={`ui-switch-label ${disabled ? "is-disabled" : ""}`}>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        disabled={disabled}
        className={`ui-switch-track ${checked ? "is-checked" : ""}`}
        onClick={() => !disabled && onChange(!checked)}
      >
        <span className="ui-switch-thumb" />
      </button>
      {label && <span>{label}</span>}
    </label>
  );
}
