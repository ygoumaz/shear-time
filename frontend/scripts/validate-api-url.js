/**
 * Validates that REACT_APP_API_URL is set and is a syntactically valid
 * absolute URL with an http/https scheme and a non-empty host.
 *
 * Feature: fly-io-migration
 * Validates: Requirements 4.4 (Property 7)
 */

const ENV_VAR_NAME = 'REACT_APP_API_URL';

/**
 * Determines whether a given value is a valid REACT_APP_API_URL.
 *
 * Per design Property 7: accepts a string if and only if it parses as an
 * absolute URL (via `new URL(value)`) with an `http` or `https` scheme and
 * a non-empty host.
 *
 * @param {unknown} value
 * @returns {{ valid: true } | { valid: false, reason: string }}
 */
function validateApiUrl(value) {
  if (value === undefined || value === null || value === '') {
    return {
      valid: false,
      reason: `${ENV_VAR_NAME} is missing or empty.`,
    };
  }

  let url;
  try {
    url = new URL(value);
  } catch (err) {
    return {
      valid: false,
      reason: `${ENV_VAR_NAME} is not a valid absolute URL: "${value}"`,
    };
  }

  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    return {
      valid: false,
      reason: `${ENV_VAR_NAME} must use an http or https scheme, got "${url.protocol}" in "${value}"`,
    };
  }

  if (!url.hostname) {
    return {
      valid: false,
      reason: `${ENV_VAR_NAME} must include a non-empty host: "${value}"`,
    };
  }

  return { valid: true };
}

/**
 * Boolean convenience wrapper around validateApiUrl, for property tests.
 *
 * @param {unknown} value
 * @returns {boolean}
 */
function isValidApiUrl(value) {
  return validateApiUrl(value).valid;
}

function main() {
  const value = process.env[ENV_VAR_NAME];
  const result = validateApiUrl(value);

  if (!result.valid) {
    console.error(`Error: ${result.reason}`);
    process.exit(1);
  }

  console.log(`${ENV_VAR_NAME} is valid: ${value}`);
  process.exit(0);
}

if (require.main === module) {
  main();
}

module.exports = { validateApiUrl, isValidApiUrl, ENV_VAR_NAME };
