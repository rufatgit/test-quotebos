import { useEffect, useLayoutEffect, useState, useCallback } from "react";
import api from "../api";
import "../authors.css";
import { Link } from "react-router-dom";
import AddAuthorForm from "./AddAuthorForm";
import { getAuthorImageUrl } from "../utils/authorImage";

function AuthorsList({ searchQuery, isAdmin }) {
  const [authors, setAuthors] = useState([]);
  const [loading, setLoading] = useState(true);

  const fetchAuthors = useCallback(async () => {
    const endpoint = searchQuery
      ? `/authors/search?q=${encodeURIComponent(searchQuery)}`
      : "/authors/";

    const response = await api.get(endpoint);
    return response.data;
  }, [searchQuery]);

  useEffect(() => {
    let active = true;

    fetchAuthors()
      .then((data) => {
        if (active) setAuthors(data);
      })
      .catch((error) => {
        if (active) console.error("Error fetching authors", error);
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, [fetchAuthors]);

  useLayoutEffect(() => {
    if (loading) return;

    const savedScroll = sessionStorage.getItem("authors-scroll");
    if (savedScroll) {
      window.scrollTo(0, parseInt(savedScroll, 10));
      sessionStorage.removeItem("authors-scroll");
    }
  }, [loading]);

  const saveScroll = () => {
    sessionStorage.setItem("authors-scroll", window.scrollY);
  };

  return (
    <div>
      <h2>List of Authors</h2>

      {loading ? (
        <p>Loading authors...</p>
      ) : (
        <div className="authors-list">
          {authors.map((author) => (
            <Link
              to={`/authors/${author.id}`}
              className="author-row"
              key={author.id}
              onClick={saveScroll}
            >
              <img
                src={getAuthorImageUrl(author.image_url, 160, author.id)}
                alt={author.name}
                className="author-photo"
                width="50"
                height="50"
                loading="lazy"
                decoding="async"
              />
              <span className="author-name">{author.name}</span>
            </Link>
          ))}
        </div>
      )}

      {isAdmin && (
        <AddAuthorForm
          addAuthor={async (data) => {
            await api.post("/authors/", data);
            const updatedAuthors = await fetchAuthors();
            setAuthors(updatedAuthors);
          }}
        />
      )}
    </div>
  );
}

export default AuthorsList;
