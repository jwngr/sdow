import pageTitles from './resources/pageTitles.json';
import wikipediaFacts from './resources/wikipediaFacts.json';

export const getWikipediaPageUrl = (pageTitle: string): string => {
  const baseUrl = 'https://en.wikipedia.org/wiki/';
  const sanitizedPageTitle = pageTitle.replace(/ /g, '_');
  return `${baseUrl}${encodeURIComponent(sanitizedPageTitle)}`;
};

const randomDraw = (values: readonly string[]) => {
  let remaining: string[] = [];
  return (): string => {
    if (remaining.length === 0) {
      remaining = [...values];
    }

    const index = Math.floor(Math.random() * remaining.length);
    return remaining.splice(index, 1)[0];
  };
};

export const getRandomPageTitle = randomDraw(pageTitles);
export const getRandomWikipediaFact = randomDraw(wikipediaFacts);

export const getNumberWithCommas = (val: number): string => {
  return val.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ',');
};

export function assertNever(x: never): never {
  throw new Error(`Unexpected object: ${x}`);
}
