import { useState } from "react";
import { api, patch, post } from "../api/client";
import type { Category } from "../api/types";
import { ErrorBox, Section, useLoad } from "../components/common";

function MappingEditor({ category, onSaved }: { category: Category; onSaved: () => void }) {
  const [text, setText] = useState(JSON.stringify(category.external_mapping, null, 2));
  const [error, setError] = useState<unknown>(null);
  const [invalid, setInvalid] = useState(false);

  async function save() {
    let mapping: unknown;
    try {
      mapping = JSON.parse(text);
      setInvalid(false);
    } catch {
      setInvalid(true);
      return;
    }
    setError(null);
    try {
      await patch(`/expense-categories/${category.category_id}`, { external_mapping: mapping });
      onSaved();
    } catch (err) {
      setError(err);
    }
  }

  return (
    <div>
      <textarea
        aria-label={`Accounting mapping for ${category.code}`}
        rows={4}
        value={text}
        onChange={(e) => setText(e.target.value)}
        spellCheck={false}
      />
      <button className="secondary" onClick={() => void save()}>
        Save mapping
      </button>
      {invalid && <p className="error">Not valid JSON.</p>}
      <ErrorBox error={error} />
    </div>
  );
}

export function CategoriesPage() {
  const categories = useLoad(() => api<Category[]>("/expense-categories"), []);
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<unknown>(null);

  async function create(event: { preventDefault(): void }) {
    event.preventDefault();
    setError(null);
    try {
      await post("/expense-categories", { code, name, description: description || null });
      setCode("");
      setName("");
      setDescription("");
      categories.reload();
    } catch (err) {
      setError(err);
    }
  }

  async function toggle(category: Category) {
    setError(null);
    try {
      await patch(`/expense-categories/${category.category_id}`, { active: !category.active });
      categories.reload();
    } catch (err) {
      setError(err);
    }
  }

  return (
    <>
      <Section title="New category">
        <form onSubmit={(e) => void create(e)} className="row-form">
          <input
            placeholder="CODE"
            value={code}
            onChange={(e) => setCode(e.target.value.toUpperCase())}
            aria-label="Code"
          />
          <input placeholder="Name" value={name} onChange={(e) => setName(e.target.value)} aria-label="Name" />
          <input
            placeholder="Description (shown to the AI classifier)"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            aria-label="Description"
          />
          <button type="submit" disabled={!code || !name}>
            Create
          </button>
        </form>
        <ErrorBox error={error} />
      </Section>
      <Section title="Categories">
        <ErrorBox error={categories.error} />
        <table>
          <thead>
            <tr>
              <th>Code</th>
              <th>Name</th>
              <th>Active</th>
              <th>Accounting mapping (per adapter)</th>
            </tr>
          </thead>
          <tbody>
            {(categories.data ?? []).map((category) => (
              <tr key={category.category_id}>
                <td>
                  <code>{category.code}</code>
                </td>
                <td>{category.name}</td>
                <td>
                  <button className="link" onClick={() => void toggle(category)}>
                    {category.active ? "active — deactivate" : "inactive — activate"}
                  </button>
                </td>
                <td>
                  <MappingEditor category={category} onSaved={categories.reload} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>
    </>
  );
}
