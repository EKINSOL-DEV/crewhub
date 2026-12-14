/* One plugin component in an error boundary (CL-259): a plugin that throws shows one plain notice in its own place and the page
   around it keeps working. Made of a Card only. */
import { Component, type ErrorInfo, type ReactNode } from "react";
import { Card } from "../components/primitives";
import { useT } from "../i18n";

function Failed({ title }: { title: string }) {
  const { t } = useT();
  return (
    <Card data-testid="plugin-failed" role="alert">
      <Card.Body>
        <p>{t("plugins.failed", { plugin: title })}</p>
      </Card.Body>
    </Card>
  );
}

interface Props {
  title: string;
  children: ReactNode;
}

export class PluginBoundary extends Component<Props, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(`plugin ${this.props.title}`, error, info.componentStack);
  }
  render() {
    return this.state.failed ? <Failed title={this.props.title} /> : this.props.children;
  }
}
