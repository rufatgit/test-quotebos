import { useCallback, useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import api from "../api";
import "../collectionDetail.css";

function CollectionDetail({ isAdmin }) {
  const [collection, setCollection] = useState(null);
  const [availableQuotes, setAvailableQuotes] = useState([]);
  const [selectedQuoteId, setSelectedQuoteId] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [removingQuoteId, setRemovingQuoteId] = useState(null);

  const { id } = useParams();

  const fetchCollection = useCallback(async () => {
    const response = await api.get(`/collections/${id}`);
    return response.data;
  }, [id]);

  useEffect(() => {
    let active = true;

    fetchCollection()
      .then((data) => {
        if (active) setCollection(data);
      })
      .catch((error) => {
        if (active) {
          console.error("Error fetching collection", error);
          setError(
            error.response?.data?.detail || "Could not load this collection.",
          );
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, [fetchCollection]);

  useEffect(() => {
    if (!isAdmin) return;

    let active = true;

    const fetchQuotes = async () => {
      try {
        const response = await api.get("/quotes/");

        if (active) {
          setAvailableQuotes(response.data);
        }
      } catch (error) {
        if (active) {
          console.error("Error fetching available quotes", error);
          setError("Could not load available quotes.");
        }
      }
    };

    fetchQuotes();

    return () => {
      active = false;
    };
  }, [isAdmin]);

  const handleAddQuote = async (event) => {
    event.preventDefault();

    if (!selectedQuoteId) {
      setError("Select a quote first.");
      return;
    }

    setSubmitting(true);
    setError("");

    try {
      await api.post(`/collections/${id}/quotes/${selectedQuoteId}`);

      const updatedCollection = await fetchCollection();

      setCollection(updatedCollection);
      setSelectedQuoteId("");
    } catch (error) {
      console.error("Error adding quote", error);
      setError(error.response?.data?.detail || "Could not add quote.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleRemoveQuote = async (quote) => {
    if (removingQuoteId !== null) return;

    if (!window.confirm("Remove this quote from the collection?")) {
      return;
    }

    setRemovingQuoteId(quote.id);
    setError("");

    try {
      await api.delete(`/collections/${id}/quotes/${quote.id}`);

      const updatedCollection = await fetchCollection();
      setCollection(updatedCollection);
    } catch (error) {
      console.error("Error removing quote", error);
      setError(error.response?.data?.detail || "Could not remove quote.");
    } finally {
      setRemovingQuoteId(null);
    }
  };

  if (loading) {
    return <div className="collection-loading">Loading...</div>;
  }

  if (!collection) {
    return (
      <div className="collection-loading" role="alert">
        {error || "Collection not found."}
      </div>
    );
  }

  const existingQuoteIds = new Set(collection.quotes.map((quote) => quote.id));

  const quotesToAdd = availableQuotes.filter(
    (quote) => !existingQuoteIds.has(quote.id),
  );

  return (
    <div className="collection-detail">
      <h1 className="collection-detail-title">{collection.title}</h1>

      {collection.description && (
        <p className="collection-detail-description">
          {collection.description}
        </p>
      )}

      {error && <p role="alert">{error}</p>}

      {isAdmin && (
        <section className="collection-quote-admin">
          <h3>Add quote to collection</h3>

          <form onSubmit={handleAddQuote}>
            <select
              value={selectedQuoteId}
              onChange={(event) => setSelectedQuoteId(event.target.value)}
              required
            >
              <option value="">Select a quote</option>

              {quotesToAdd.map((quote) => (
                <option key={quote.id} value={quote.id}>
                  #{quote.id} — {quote.quote}
                  {quote.author ? ` (${quote.author})` : ""}
                </option>
              ))}
            </select>

            <button type="submit" disabled={submitting || !selectedQuoteId}>
              {submitting ? "Adding..." : "Add quote"}
            </button>
          </form>

          {quotesToAdd.length === 0 && (
            <p>All available quotes are already in this collection.</p>
          )}
        </section>
      )}

      <div className="collection-detail-quotes">
        {collection.quotes.map((quote) => (
          <div className="collection-quote-card" key={quote.id}>
            <p className="quote-text">"{quote.quote}"</p>
            <p className="quote-author">- {quote.author || "Unknown author"}</p>

            {isAdmin && (
              <button
                type="button"
                onClick={() => handleRemoveQuote(quote)}
                disabled={removingQuoteId !== null}
              >
                {removingQuoteId === quote.id
                  ? "Removing..."
                  : "Remove from collection"}
              </button>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

export default CollectionDetail;
