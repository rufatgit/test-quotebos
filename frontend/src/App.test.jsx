// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, cleanup } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  clearCsrfToken: vi.fn(),
  refreshCsrfToken: vi.fn(),
  logoutSession: vi.fn(),
}));

vi.mock("./api", () => ({
  default: { get: mocks.get },
  clearCsrfToken: mocks.clearCsrfToken,
  refreshCsrfToken: mocks.refreshCsrfToken,
  logoutSession: mocks.logoutSession,
}));

vi.mock("./components/Navbar", () => ({
  default: ({ isLoggedIn, onLogout }) => React.createElement(
    "div",
    null,
    React.createElement("span", null, isLoggedIn ? "Authenticated" : "Anonymous"),
    React.createElement("button", { onClick: onLogout }, "Logout"),
  ),
}));

vi.mock("./components/Footer", () => ({ default: () => null }));
vi.mock("./components/Quotes", () => ({ default: () => null }));
vi.mock("./components/AuthorsList", () => ({ default: () => null }));
vi.mock("./components/AuthorDetail", () => ({ default: () => null }));
vi.mock("./components/CollectionsList", () => ({ default: () => null }));
vi.mock("./components/CollectionDetail", () => ({ default: () => null }));
vi.mock("./components/QuoteOfTheDay", () => ({ default: () => null }));
vi.mock("./components/LoginForm", () => ({ default: () => null }));
vi.mock("./components/SignupForm", () => ({ default: () => null }));
vi.mock("./components/SearchResults", () => ({ default: () => null }));

import App from "./App";

describe("App session lifecycle", () => {
  beforeEach(() => {
    mocks.get.mockResolvedValue({ data: { id: 8, email: "member@example.com", role: "user" } });
    mocks.refreshCsrfToken.mockResolvedValue("memory-only-csrf");
    mocks.logoutSession.mockResolvedValue(undefined);
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    window.localStorage.clear();
  });

  it("restores the current user from the HttpOnly-cookie API after reload and refreshes CSRF", async () => {
    window.localStorage.setItem("token", "obsolete-jwt-value");
    render(React.createElement(MemoryRouter, null, React.createElement(App)));
    await screen.findByText("Authenticated");
    expect(mocks.get).toHaveBeenCalledWith("/users/me");
    expect(mocks.refreshCsrfToken).toHaveBeenCalledTimes(1);
    expect(window.localStorage.getItem("token")).toBeNull();
  });

  it("clears authenticated UI state when a request reports 401", async () => {
    render(React.createElement(MemoryRouter, null, React.createElement(App)));
    await screen.findByText("Authenticated");
    window.dispatchEvent(new Event("quotivus:unauthorized"));
    await screen.findByText("Anonymous");
    expect(mocks.clearCsrfToken).toHaveBeenCalled();
  });

  it("revokes the server session before clearing local UI state on logout", async () => {
    render(React.createElement(MemoryRouter, null, React.createElement(App)));
    await screen.findByText("Authenticated");
    fireEvent.click(screen.getByText("Logout"));
    await waitFor(() => expect(mocks.logoutSession).toHaveBeenCalledTimes(1));
    await screen.findByText("Anonymous");
  });

  it("keeps authenticated UI state when server logout fails", async () => {
    mocks.logoutSession.mockRejectedValueOnce(new Error("request failed"));
    render(React.createElement(MemoryRouter, null, React.createElement(App)));
    await screen.findByText("Authenticated");
    fireEvent.click(screen.getByText("Logout"));
    await waitFor(() => expect(mocks.logoutSession).toHaveBeenCalledTimes(1));
    expect(screen.getByText("Authenticated")).toBeTruthy();
    expect(mocks.clearCsrfToken).not.toHaveBeenCalled();
  });
});
