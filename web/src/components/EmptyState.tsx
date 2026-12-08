import { Link } from "react-router-dom";

export interface EmptyAction {
  label: string;
  /** 给了 to 渲染成链接，否则渲染成按钮 */
  to?: string;
  onClick?: () => void;
}

export function EmptyState({ text, action }: { text: string; action?: EmptyAction }) {
  return (
    <div className="empty-state">
      <p>{text}</p>
      {action &&
        (action.to ? (
          <Link to={action.to}>{action.label}</Link>
        ) : (
          <button type="button" onClick={action.onClick}>
            {action.label}
          </button>
        ))}
    </div>
  );
}
