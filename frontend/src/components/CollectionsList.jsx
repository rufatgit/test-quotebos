import { useCallback, useEffect, useLayoutEffect, useState } from "react";
import { Link } from "react-router-dom";
import api from "../api";
import "../collections.css";

function CollectionsList({ searchQuery, isAdmin }) {
  const [collections, setCollections] = useState([]);
  const [loading, setLoading] = useState(true);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [deletingCollectionId, setDeletingCollectionId] = useState(null);

  const fetchCollections = useCallback(async () => {
    const endpoint = searchQuery
      ? `/collections/search?q=${encodeURIComponent(searchQuery)}`
      : "/collections/";

    const response = await api.get(endpoint);
    return response.data;
  }, [searchQuery]);

  useEffect(() => {
    let active = true;

    const delayDebounce = setTimeout(() => {
      fetchCollections()
        .then((data) => {
          if (active) {
            setCollections(data);
            setError("");
          }
        })
        .catch((error) => {
          if (active) {
            console.error("Error fetching collections", error);
            setError("Could not load collections.");
          }
        })
        .finally(() => {
          if (active) setLoading(false);
        });
    }, 300);

    return () => {
      active = false;
      clearTimeout(delayDebounce);
    };
  }, [fetchCollections]);

  useLayoutEffect(() => {
    if (loading) return;

    const savedScroll = sessionStorage.getItem("collections-scroll");

    if (savedScroll) {
      window.scrollTo(0, parseInt(savedScroll, 10));
      sessionStorage.removeItem("collections-scroll");
    }
  }, [loading]);

  const saveScroll = () => {
    sessionStorage.setItem("collections-scroll", window.scrollY);
  };

  const handleCreate = async (event) => {
    event.preventDefault();

    if (!isAdmin || submitting) return;

    if (!title.trim()) {
      setError("Collection title is required.");
      return;
    }

    setSubmitting(true);
    setError("");

    try {
      await api.post("/collections/", {
        title: title.trim(),
        description: description.trim() || null,
      });

      setTitle("");
      setDescription("");

      const updatedCollections = await fetchCollections();
      setCollections(updatedCollections);
    } catch (error) {
      console.error("Error creating collection", error);
      setError(error.response?.data?.detail || "Could not create collection.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (collection) => {
    if (!isAdmin || deletingCollectionId !== null) return;

    if (!window.confirm(`Delete collection "${collection.title}"?`)) {
      return;
    }

    setDeletingCollectionId(collection.id);
    setError("");

    try {
      await api.delete(`/collections/${collection.id}`);

      const updatedCollections = await fetchCollections();
      setCollections(updatedCollections);
    } catch (error) {
      console.error("Error deleting collection", error);
      setError(error.response?.data?.detail || "Could not delete collection.");
    } finally {
      setDeletingCollectionId(null);
    }
  };

  return (
    <div>
      <h2>Collections</h2>

      {isAdmin && (
        <section className="collection-admin-form">
          <h3>Create collection</h3>

          <form onSubmit={handleCreate}>
            <div>
              <label htmlFor="collection-title">Title</label>
              <input
                id="collection-title"
                type="text"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                required
              />
            </div>

            <div>
              <label htmlFor="collection-description">Description</label>
              <textarea
                id="collection-description"
                value={description}
                onChange={(event) => setDescription(event.target.value)}
              />
            </div>

            <button type="submit" disabled={submitting}>
              {submitting ? "Creating..." : "Create collection"}
            </button>
          </form>
        </section>
      )}

      {error && <p role="alert">{error}</p>}

      {loading ? (
        <p>Loading collections...</p>
      ) : (
        <div className="collections-list">
          {collections.map((collection) => (
            <div className="collection-row" key={collection.id}>
              <Link
                to={`/collections/${collection.id}`}
                className="collection-link"
                onClick={saveScroll}
              >
                <span className="collection-title">{collection.title}</span>
                <span className="collection-description">
                  {collection.description}
                </span>
              </Link>

              {isAdmin && (
                <button
                  type="button"
                  onClick={() => handleDelete(collection)}
                  disabled={deletingCollectionId !== null}
                >
                  {deletingCollectionId === collection.id
                    ? "Deleting..."
                    : "Delete"}
                </button>
              )}
            </div>
          ))}

          {!collections.length && <p>No collections found.</p>}
        </div>
      )}
    </div>
  );
}

export default CollectionsList;
