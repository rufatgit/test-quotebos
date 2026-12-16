import { useState } from "react";
import api from "../api";
import "../loginForm.css";

function SignupForm({ onSignupSuccess, onClose }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");

  const handleSubmit = async (event) => {
    event.preventDefault();
    setError("");

    try {
      await api.post("/users/signup", { email, password });
      onSignupSuccess();
    } catch (err) {
      if (err.response?.status === 429) {
        setError("Too many signup attempts. Please wait before trying again.");
      } else if (err.response?.status === 503) {
        setError("Signup is temporarily unavailable. Please try again.");
      } else if (err.response?.status === 422) {
        setError("Check the email address and use a password of 15–128 characters.");
      } else {
        setError("Something went wrong. Please try again.");
      }
    }
  };

  return (
    <div className="login-overlay">
      <div className="login-modal">
        <button className="login-close" onClick={onClose}>
          ×
        </button>
        <h2>Sign Up</h2>

        <form onSubmit={handleSubmit}>
          <input
            type="email"
            placeholder="Email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
          />
          <input
            type="password"
            placeholder="Password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
          <small>Use at least 15 characters.</small>
          {error && <p className="login-error">{error}</p>}
          <button type="submit">Sign Up</button>
        </form>
      </div>
    </div>
  );
}

export default SignupForm;
