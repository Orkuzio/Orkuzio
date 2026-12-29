from app.services.retrieval import chunk_text, rank, select


def test_chunks_overlap_and_cover_the_text() -> None:
    text = "\n\n".join(f"Paragrafo {i}: " + "parola " * 40 for i in range(20))
    chunks = chunk_text("doc", text)
    assert len(chunks) > 3 and all(len(c.text) <= 1_200 for c in chunks)
    assert chunks[0].text.startswith("Paragrafo 0") and "Paragrafo 19" in chunks[-1].text


def test_rank_and_select_by_relevance() -> None:
    chunks = chunk_text("a", "Il gatto dorme sul divano.") + chunk_text(
        "b", "La funzione total calcola il totale con IVA."
    )
    ranked = rank(chunks, "dove si calcola il totale IVA?")
    assert ranked[0][1].source == "b" and ranked[0][0] > ranked[1][0]
    assert [c.source for c in select(chunks, "totale IVA", budget=60)] == ["b"]
