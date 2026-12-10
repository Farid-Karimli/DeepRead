import type { PaperMageBox } from '../api/types.ts';

/**
 * Max normalized width/height for a highlight, by entity type. Boxes above these
 * usually mean PaperMage merged tokens across columns or pages (see token-union
 * boxes in process_pdf), not the span the agent intended.
 *
 * Sentences and other entities are a few lines at most. A paragraph is a block of
 * lines, so it may be much taller, and on single-column pages (e.g. appendices)
 * nearly as wide as the page body.
 */
export const PAPERMAGE_HIGHLIGHT_MAX_WIDTH = 0.55;
export const PAPERMAGE_HIGHLIGHT_MAX_HEIGHT = 0.12;
export const PAPERMAGE_PARAGRAPH_MAX_WIDTH = 0.9;
export const PAPERMAGE_PARAGRAPH_MAX_HEIGHT = 0.6;

export type PaperMageBoxLike = Pick<PaperMageBox, 'l' | 't' | 'w' | 'h'>;

export function isPlausiblePaperMageHighlightBox(
    box: PaperMageBoxLike,
    entityType?: string,
): boolean {
    const { w, h, l, t } = box;
    const isParagraph = entityType === 'paragraph';
    const maxWidth = isParagraph ? PAPERMAGE_PARAGRAPH_MAX_WIDTH : PAPERMAGE_HIGHLIGHT_MAX_WIDTH;
    const maxHeight = isParagraph ? PAPERMAGE_PARAGRAPH_MAX_HEIGHT : PAPERMAGE_HIGHLIGHT_MAX_HEIGHT;
    if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) {
        return false;
    }
    if (w > maxWidth || h > maxHeight) {
        return false;
    }
    if (l < 0 || t < 0 || l + w > 1.001 || t + h > 1.001) {
        return false;
    }
    return true;
}
