// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { AxiosHeaders } from "axios";
import api, { clearCsrfToken, logoutSession, refreshCsrfToken } from "./api";

const requestHandler = () => api.interceptors.request.handlers[0].fulfilled;
const rejectResponse = () => api.interceptors.response.handlers[0].rejected;

describe("session API client", () => {
  afterEach(() => {
    clearCsrfToken();
    vi.restoreAllMocks();
  });

  it("sends cookies and adds the in-memory CSRF token to unsafe requests", async () => {
    const get = vi.spyOn(api, "get").mockResolvedValue({ data: { csrf_token: "sync-token" } });
    expect(api.defaults.withCredentials).toBe(true);
    const config = await requestHandler()({
      method: "post",
      url: "/authors/",
      headers: new AxiosHeaders(),
    });
    expect(config.headers.get("X-CSRF-Token")).toBe("sync-token");
    expect(get).toHaveBeenCalledWith("/users/csrf", { _csrfBootstrap: true });
  });

  it("leaves safe requests and login/signup outside CSRF bootstrap", async () => {
    const get = vi.spyOn(api, "get").mockResolvedValue({ data: { csrf_token: "unused" } });
    const safe = await requestHandler()({ method: "get", url: "/quotes/", headers: new AxiosHeaders() });
    const login = await requestHandler()({ method: "post", url: "/users/login", headers: new AxiosHeaders() });
    const signup = await requestHandler()({ method: "post", url: "/users/signup", headers: new AxiosHeaders() });
    expect(safe.headers.has("X-CSRF-Token")).toBe(false);
    expect(login.headers.has("X-CSRF-Token")).toBe(false);
    expect(signup.headers.has("X-CSRF-Token")).toBe(false);
    expect(get).not.toHaveBeenCalled();
  });

  it("clears in-memory CSRF and signals expired authenticated sessions on 401", async () => {
    const listener = vi.fn();
    window.addEventListener("quotivus:unauthorized", listener);
    const error = { response: { status: 401 }, config: { url: "/users/me" } };
    await expect(rejectResponse()(error)).rejects.toBe(error);
    expect(listener).toHaveBeenCalledTimes(1);
    window.removeEventListener("quotivus:unauthorized", listener);
  });

  it("logout sends the revocation request through the backend client", async () => {
    const post = vi.spyOn(api, "post").mockResolvedValue({ status: 204 });
    await logoutSession();
    expect(post).toHaveBeenCalledWith("/users/logout");
  });

  it("does not retry logout without CSRF after a non-expiry response", async () => {
    const forbidden = { response: { status: 403 } };
    const post = vi.spyOn(api, "post").mockRejectedValue(forbidden);
    await expect(logoutSession()).rejects.toBe(forbidden);
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("clears an expired session cookie after CSRF bootstrap returns 401", async () => {
    const unauthorized = { response: { status: 401 } };
    const post = vi
      .spyOn(api, "post")
      .mockRejectedValueOnce(unauthorized)
      .mockResolvedValueOnce({ status: 204 });
    await logoutSession();
    expect(post).toHaveBeenNthCalledWith(2, "/users/logout", {}, { _skipCsrf: true });
  });

  it("can refresh the synchronizer token after a page reload", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ data: { csrf_token: "reloaded-token" } });
    await expect(refreshCsrfToken()).resolves.toBe("reloaded-token");
  });
});
