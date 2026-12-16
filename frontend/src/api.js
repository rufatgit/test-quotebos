import axios from "axios";

const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL ?? "http://localhost:8000",
  withCredentials: true,
});

let csrfToken = null;
let csrfRequest = null;

const isSafeMethod = (method) => ["get", "head", "options"].includes((method ?? "get").toLowerCase());
const isPublicAuthRequest = (url = "") =>
  /\/users\/(login|signup)\/?(?:\?.*)?$/.test(url);

export const clearCsrfToken = () => {
  csrfToken = null;
  csrfRequest = null;
};

export const refreshCsrfToken = async () => {
  if (!csrfRequest) {
    csrfRequest = api
      .get("/users/csrf", { _csrfBootstrap: true })
      .then(({ data }) => {
        csrfToken = data.csrf_token;
        return csrfToken;
      })
      .finally(() => {
        csrfRequest = null;
      });
  }
  return csrfRequest;
};

export const logoutSession = async () => {
  try {
    await api.post("/users/logout");
  } catch (error) {
    // A failed CSRF bootstrap returns 401 when the session is already gone.
    // The server permits clearing an unusable cookie without a CSRF token.
    if (error.response?.status !== 401) throw error;
    await api.post("/users/logout", {}, { _skipCsrf: true });
  }
};

api.interceptors.request.use(async (config) => {
  if (
    !isSafeMethod(config.method) &&
    !isPublicAuthRequest(config.url) &&
    !config._skipCsrf
  ) {
    const token = csrfToken ?? (await refreshCsrfToken());
    config.headers.set("X-CSRF-Token", token);
  }
  return config;
});

api.interceptors.response.use(
  (response) => response,
  (error) => {
    clearCsrfToken();
    if (
      error.response?.status === 401 &&
      !isPublicAuthRequest(error.config?.url)
    ) {
      window.dispatchEvent(new Event("quotivus:unauthorized"));
    }
    return Promise.reject(error);
  },
);

export default api;
