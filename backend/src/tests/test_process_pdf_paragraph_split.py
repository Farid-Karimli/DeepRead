from src.process_pdf import split_paragraph_rows


def row(page, left, right, text):
    return (page, left, right, text)


def test_splits_after_short_sentence_ending_row():
    # The CURL / MAE paragraph from the Atari-PB paper, merged by PaperMage.
    rows = [
        row(2, 0.502, 0.885, "CURL: Contrastive Unsupervised Reinforcement Learning"),
        row(2, 0.502, 0.885, "(Laskin et al., 2020b) learns the spatial feature of images"),
        row(2, 0.502, 0.885, "using augmentation functions and InfoNCE loss. It operates"),
        row(2, 0.502, 0.885, "by ensuring that two augmented instances of the same image"),
        row(2, 0.502, 0.744, "are encoded similarly in latent space."),
        row(2, 0.502, 0.885, "MAE: Masked Autoencoder (He et al., 2022) learns the"),
        row(2, 0.502, 0.885, "spatial structure of images by reconstructing masked images"),
        row(2, 0.502, 0.858, "map, inspired by Seo et al. (2023a); Xiao et al. (2021)."),
    ]
    assert split_paragraph_rows(rows) == [[0, 1, 2, 3, 4], [5, 6, 7]]


def test_short_row_without_sentence_end_is_not_a_cut():
    rows = [
        row(0, 0.1, 0.5, "exities found in real-world scenarios. More recent"),
        row(0, 0.1, 0.3, "More recent"),
        row(0, 0.1, 0.5, "research has begun to investigate the pre-trained"),
    ]
    assert split_paragraph_rows(rows) == [[0, 1, 2]]


def test_spaced_letters_from_table_headers_are_not_a_cut():
    rows = [row(0, 0.1, 0.5, "full width row of words here"), row(0, 0.1, 0.2, "A v g ."), row(0, 0.1, 0.5, "N o r m")]
    assert split_paragraph_rows(rows) == [[0, 1, 2]]


def test_column_or_page_break_is_not_a_cut():
    rows = [
        row(0, 0.1, 0.5, "A full width line of words in the left column"),
        row(0, 0.1, 0.3, "ends the left column here."),
        row(0, 0.55, 0.9, "continues in the right column"),
        row(1, 0.1, 0.5, "and on the next page"),
    ]
    assert split_paragraph_rows(rows) == [[0, 1, 2, 3]]
