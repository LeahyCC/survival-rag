/**
 * Turn the model's "[2]" citations into markdown links to the matching source card.
 * Skips "[2](" so a real markdown link the model wrote is left alone.
 */
export function linkCitations(markdown: string): string {
  return markdown.replace(/\[(\d+)\](?!\()/g, '[[$1]](#source-$1)')
}
