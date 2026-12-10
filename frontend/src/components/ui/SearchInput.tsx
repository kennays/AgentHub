import { Search, X } from "lucide-react";

export function SearchInput({
  value,
  onChange,
  placeholder,
  clearTitle,
  className,
}: {
  value: string;
  onChange: (next: string) => void;
  placeholder?: string;
  clearTitle?: string;
  className?: string;
}) {
  return (
    <div className={`ui-input-wrap ${className || ""}`}>
      <span className="ui-input-icon">
        <Search size={13} />
      </span>
      <input
        type="text"
        className={`ui-input has-icon ${value ? "has-clear" : ""}`}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
      />
      {value && (
        <button
          type="button"
          className="ui-input-clear"
          title={clearTitle}
          onClick={() => onChange("")}
        >
          <X size={13} />
        </button>
      )}
    </div>
  );
}
