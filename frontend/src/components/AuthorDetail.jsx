import { useEffect, useState, useCallback } from "react";
import { useParams } from "react-router-dom";
import api from "../api";
import "../authorDetail.css";
import { getAuthorImageUrl } from "../utils/authorImage";

function AuthorDetail({ isAdmin }) {
  const [author, setAuthor] = useState(null);
  const [isEditing, setIsEditing] = useState(false);
  const [editForm, setEditForm] = useState({
    name: "",
    image_url: "",
    bio: "",
    born: "",
    died: "",
    profession: "",
  });

  const { id } = useParams();

  const fetchAuthor = useCallback(async () => {
    const response = await api.get(`/authors/${id}`);
    return response.data;
  }, [id]);

  const applyAuthor = (data) => {
    setAuthor(data);
    setEditForm({
      name: data.name || "",
      image_url: data.image_url || "",
      bio: data.bio || "",
      born: data.born || "",
      died: data.died || "",
      profession: data.profession || "",
    });
  };

  useEffect(() => {
    let active = true;

    fetchAuthor()
      .then((data) => {
        if (active) applyAuthor(data);
      })
      .catch((error) => {
        if (active) console.error("Error fetching author", error);
      });

    return () => {
      active = false;
    };
  }, [fetchAuthor]);

  const handleUpdate = async () => {
    if (!isAdmin) return;

    try {
      await api.put(`/authors/${id}`, editForm);
      setIsEditing(false);
      const data = await fetchAuthor();
      applyAuthor(data);
    } catch (error) {
      console.error("Error updating author", error);
    }
  };

  if (!author) return <div className="author-detail-loading">Loading...</div>;

  if (isAdmin && isEditing) {
    return (
      <div className="author-detail">
        <input
          value={editForm.name}
          onChange={(e) => setEditForm({ ...editForm, name: e.target.value })}
          placeholder="Name"
        />
        <input
          value={editForm.image_url}
          onChange={(e) =>
            setEditForm({ ...editForm, image_url: e.target.value })
          }
          placeholder="Image URL"
        />
        <input
          value={editForm.bio}
          onChange={(e) => setEditForm({ ...editForm, bio: e.target.value })}
          placeholder="Bio"
        />
        <input
          value={editForm.born}
          onChange={(e) => setEditForm({ ...editForm, born: e.target.value })}
          placeholder="Born"
        />
        <input
          value={editForm.died}
          onChange={(e) => setEditForm({ ...editForm, died: e.target.value })}
          placeholder="Died"
        />
        <input
          value={editForm.profession}
          onChange={(e) =>
            setEditForm({ ...editForm, profession: e.target.value })
          }
          placeholder="Profession"
        />
        <div className="author-detail-actions">
          <button onClick={handleUpdate}>Save</button>
          <button onClick={() => setIsEditing(false)}>Cancel</button>
        </div>
      </div>
    );
  }

  return (
    <div className="author-detail">
      <img
        src={getAuthorImageUrl(author.image_url, 800, author.id)}
        alt={author.name}
        className="author-detail-photo"
        width="160"
        height="160"
        decoding="async"
      />
      <h1 className="author-detail-name">{author.name}</h1>

      {(author.born || author.died) && (
        <p className="author-detail-dates">
          {author.born || "?"} – {author.died || "Present"}
        </p>
      )}

      {author.profession && (
        <p className="author-detail-profession">{author.profession}</p>
      )}

      {author.bio && <p className="author-detail-bio">{author.bio}</p>}

      {isAdmin && (
        <div className="author-detail-actions">
          <button onClick={() => setIsEditing(true)}>Edit</button>
        </div>
      )}
    </div>
  );
}

export default AuthorDetail;
