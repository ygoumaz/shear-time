/**
 * Standalone Jest config for tests under scripts/ (build-time Node
 * scripts), run independently of react-scripts test's src-only default
 * testMatch/roots.
 */
module.exports = {
  rootDir: __dirname,
  testEnvironment: 'node',
  testMatch: ['**/*.test.js'],
};
