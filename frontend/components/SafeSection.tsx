"use client";
import { Component, ReactNode } from "react";

/** Keeps one section's error from taking down the whole page, and says what went wrong. */
export class SafeSection extends Component<{ name: string; children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) { return { error }; }
  render() {
    if (this.state.error) return (
      <div className="rounded-xl border border-warn/40 bg-warn/5 p-3 text-sm">
        <p><b>{this.props.name}</b> couldn&apos;t load. The rest of the page still works.</p>
        <p className="mt-1 break-words text-xs text-muted">Error: {this.state.error.message}</p>
        <button className="mt-1 text-xs underline" onClick={() => this.setState({ error: null })}>Try again</button>
      </div>);
    return this.props.children;
  }
}
