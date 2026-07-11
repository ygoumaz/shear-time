/**
 * Property-based and example-based tests for scripts/validate-api-url.js.
 *
 * Run directly with Jest (bypassing react-scripts test's src-only default
 * testMatch/roots) via:
 *   npx jest --config scripts/jest.config.js
 * or the npm script:
 *   npm run test:scripts
 *
 * Feature: fly-io-migration, Property 7: The REACT_APP_API_URL build-time
 * validator accepts only syntactically valid absolute URLs
 */

const fc = require('fast-check');
const {
  validateApiUrl,
  isValidApiUrl,
  ENV_VAR_NAME,
} = require('./validate-api-url');

/**
 * Independent reference check re-deriving the same rule from `new URL`,
 * per design.md's exact wording for Property 7: a value is valid iff it
 * parses as an absolute URL with an http/https scheme and a non-empty host.
 */
function referenceIsValid(value) {
  if (value === undefined || value === null || value === '') {
    return false;
  }
  let url;
  try {
    url = new URL(value);
  } catch (err) {
    return false;
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    return false;
  }
  return url.hostname.length > 0;
}

// Arbitrary that builds well-formed absolute http/https URLs so property
// runs get good coverage of the "accept" side, not just random garbage.
const validUrlArbitrary = fc
  .tuple(
    fc.constantFrom('http', 'https'),
    fc.stringMatching(/^[a-z0-9](?:[a-z0-9-]{0,10}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,10}[a-z0-9])?)*$/).filter((h) => h.length > 0),
    fc.constantFrom('', '/', '/path', '/path/segment?query=1', '/a#frag'),
  )
  .map(([scheme, host, path]) => `${scheme}://${host}${path}`);

// Mix arbitrary strings (covers empty, whitespace, unicode, garbage) with
// generated well-formed URLs so both valid and invalid cases get exercised.
const mixedValueArbitrary = fc.oneof(
  fc.string(),
  fc.constant(undefined),
  validUrlArbitrary,
);

// Feature: fly-io-migration, Property 7: The REACT_APP_API_URL build-time validator accepts only syntactically valid absolute URLs
describe('Property 7: REACT_APP_API_URL build-time validator', () => {
  test('isValidApiUrl agrees with the independent new URL()-based reference check', () => {
    fc.assert(
      fc.property(mixedValueArbitrary, (value) => {
        expect(isValidApiUrl(value)).toBe(referenceIsValid(value));
      }),
      { numRuns: 20 },
    );
  });

  test('every rejection reason names REACT_APP_API_URL', () => {
    fc.assert(
      fc.property(mixedValueArbitrary, (value) => {
        const result = validateApiUrl(value);
        if (!result.valid) {
          expect(result.reason).toContain(ENV_VAR_NAME);
        }
      }),
      { numRuns: 20 },
    );
  });
});

describe('validateApiUrl / isValidApiUrl example cases', () => {
  test('missing (undefined) value is rejected and names REACT_APP_API_URL', () => {
    const result = validateApiUrl(undefined);
    expect(result.valid).toBe(false);
    expect(result.reason).toContain(ENV_VAR_NAME);
    expect(isValidApiUrl(undefined)).toBe(false);
  });

  test('empty string is rejected and names REACT_APP_API_URL', () => {
    const result = validateApiUrl('');
    expect(result.valid).toBe(false);
    expect(result.reason).toContain(ENV_VAR_NAME);
    expect(isValidApiUrl('')).toBe(false);
  });

  test('a valid https URL is accepted', () => {
    expect(isValidApiUrl('https://coiffeuse-backend.fly.dev')).toBe(true);
    expect(validateApiUrl('https://coiffeuse-backend.fly.dev').valid).toBe(true);
  });

  test('a valid http URL is accepted', () => {
    expect(isValidApiUrl('http://localhost:5000')).toBe(true);
    expect(validateApiUrl('http://localhost:5000').valid).toBe(true);
  });

  test('a non-URL string is rejected and names REACT_APP_API_URL', () => {
    const result = validateApiUrl('not a url');
    expect(result.valid).toBe(false);
    expect(result.reason).toContain(ENV_VAR_NAME);
  });

  test('a URL with a non-http(s) scheme is rejected and names REACT_APP_API_URL', () => {
    const result = validateApiUrl('ftp://example.com');
    expect(result.valid).toBe(false);
    expect(result.reason).toContain(ENV_VAR_NAME);
  });

  test('a URL-like string with no host is rejected and names REACT_APP_API_URL', () => {
    const result = validateApiUrl('https://');
    expect(result.valid).toBe(false);
    expect(result.reason).toContain(ENV_VAR_NAME);
  });
});
