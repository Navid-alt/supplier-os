import { Component, ErrorInfo, ReactNode } from "react";
import { t } from "../i18n";

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
}

export default class ErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false };

  static getDerivedStateFromError(): State {
    return { hasError: true };
  }

  componentDidCatch(_error: Error, _info: ErrorInfo): void {
    // Error UI rendered below; keep console clean in production tests.
  }

  render() {
    if (this.state.hasError) {
      return (
        <div
          role="alert"
          className="max-w-lg mx-auto mt-16 p-6 bg-white rounded-xl shadow border border-rose-200 space-y-3"
        >
          <h2 className="text-lg font-semibold text-rose-800">
            {t("app.errorTitle")}
          </h2>
          <p className="text-sm text-slate-600">{t("app.errorBody")}</p>
          <button
            type="button"
            onClick={() => window.location.reload()}
            className="bg-slate-900 text-white px-4 py-2 rounded-lg text-sm font-medium"
          >
            {t("app.reload")}
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
