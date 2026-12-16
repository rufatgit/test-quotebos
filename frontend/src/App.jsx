import "./App.css";
import Footer from "./components/Footer";
import Navbar from "./components/Navbar";
import QuoteList from "./components/Quotes";
import { useEffect, useState } from "react";
import { Routes, Route } from "react-router-dom";
import api, { clearCsrfToken, logoutSession, refreshCsrfToken } from "./api";
import AuthorsList from "./components/AuthorsList";
import AuthorDetail from "./components/AuthorDetail";
import CollectionsList from "./components/CollectionsList";
import CollectionDetail from "./components/CollectionDetail";
import QuoteOfTheDay from "./components/QuoteOfTheDay";
import LoginForm from "./components/LoginForm";
import SignupForm from "./components/SignupForm";
import SearchResults from "./components/SearchResults";

const App = () => {
  const [searchQuery, setSearchQuery] = useState("");
  const [isLoggedIn, setIsLoggedIn] = useState(false);
  const [currentUser, setCurrentUser] = useState(null);

  const [showLogin, setShowLogin] = useState(false);
  const [showSignup, setShowSignup] = useState(false);

  // The HttpOnly cookie restores authentication; no browser storage is used.
  useEffect(() => {
    let cancelled = false;
    // Remove credentials left by the former JWT build; this never reads or
    // reuses the value and no longer stores authentication in browser storage.
    try {
      window.localStorage.removeItem("token");
    } catch {
      // Storage may be unavailable in hardened or privacy-restricted browsers.
    }

    const loadCurrentUser = async () => {
      try {
        const response = await api.get("/users/me");
        await refreshCsrfToken();

        if (!cancelled) {
          setCurrentUser(response.data);
          setIsLoggedIn(true);
        }
      } catch (error) {
        if (!cancelled && error.response?.status === 401) {
          clearCsrfToken();
          setCurrentUser(null);
          setIsLoggedIn(false);
        }
      }
    };

    loadCurrentUser();

    const handleUnauthorized = () => {
      if (!cancelled) {
        setCurrentUser(null);
        setIsLoggedIn(false);
        clearCsrfToken();
      }
    };
    window.addEventListener("quotivus:unauthorized", handleUnauthorized);

    return () => {
      cancelled = true;
      window.removeEventListener("quotivus:unauthorized", handleUnauthorized);
    };
  }, []);

  const isAdmin = currentUser?.role === "admin";

  // Retrieve the user and role after successful login.
  const handleLoginSuccess = async () => {
    try {
      const response = await api.get("/users/me");
      await refreshCsrfToken();
      setCurrentUser(response.data);
      setIsLoggedIn(true);
      setShowLogin(false);
    } catch {
      setCurrentUser(null);
    }
  };

  const handleSignupSuccess = () => {
    setShowSignup(false);
    setShowLogin(true);
  };

  const handleLogout = async () => {
    try {
      await logoutSession();
      clearCsrfToken();
      setCurrentUser(null);
      setIsLoggedIn(false);
    } catch {
      // Do not surface credential-bearing transport errors in the UI or logs.
    }
  };

  return (
    <div className="App">
      <Navbar
        onSearch={setSearchQuery}
        onLogoClick={() => setSearchQuery("")}
        searchQuery={searchQuery}
        isLoggedIn={isLoggedIn}
        onLoginClick={() => setShowLogin(true)}
        onLogout={handleLogout}
      />

      {showLogin && (
        <LoginForm
          onLoginSuccess={handleLoginSuccess}
          onClose={() => setShowLogin(false)}
          onSwitchToSignup={() => {
            setShowLogin(false);
            setShowSignup(true);
          }}
        />
      )}

      {showSignup && (
        <SignupForm
          onSignupSuccess={handleSignupSuccess}
          onClose={() => setShowSignup(false)}
        />
      )}

      <main className="content">
        <div className="container">
          <Routes>
            <Route
              path="/"
              element={
                <QuoteList searchQuery={searchQuery} isAdmin={isAdmin} />
              }
            />

            <Route
              path="/authors"
              element={
                <AuthorsList searchQuery={searchQuery} isAdmin={isAdmin} />
              }
            />

            <Route
              path="/authors/:id"
              element={<AuthorDetail isAdmin={isAdmin} />}
            />

            <Route
              path="/collections"
              element={
                <CollectionsList searchQuery={searchQuery} isAdmin={isAdmin} />
              }
            />

            <Route
              path="/collections/:id"
              element={<CollectionDetail isAdmin={isAdmin} />}
            />

            <Route path="/quoteoftheday" element={<QuoteOfTheDay />} />
            <Route path="/search" element={<SearchResults />} />
          </Routes>
        </div>
      </main>

      <Footer />
    </div>
  );
};

export default App;
