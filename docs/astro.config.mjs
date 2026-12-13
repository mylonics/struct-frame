import { readFileSync } from 'node:fs';
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

// Shared Mylonics styles — cloned into docs/mylonics-styles during CI.
// For local dev, clone manually:
//   git clone https://github.com/mylonics/mylonics-styles.git docs/mylonics-styles
import { mylonicsStarlightDefaults } from './mylonics-styles/starlight/config-helpers';

// Highlight ```sf code fences with the VS Code extension's TextMate grammar (the same
// file the extension ships, so the docs and the editor always agree). Shiki takes the
// language id from the grammar's `name`.
const sfGrammar = {
  ...JSON.parse(
    readFileSync(new URL('../editors/vscode/syntaxes/sf.tmLanguage.json', import.meta.url), 'utf8'),
  ),
  name: 'sf',
  aliases: ['struct-frame'],
};

const starlightDefaults = mylonicsStarlightDefaults('Struct Frame', {
  github: 'https://github.com/mylonics/struct-frame',
  extraCss: ['./src/styles/custom.css'],
  headOptions: {
    ogImage:
      'https://raw.githubusercontent.com/mylonics/struct-frame/main/docs/src/assets/logo.png',
    keywords: [
      'struct frame',
      'protocol buffer',
      'code generation',
      'serialization',
      'C code generator',
      'C++ code generator',
      'TypeScript code generator',
      'Python code generator',
      'GraphQL code generator',
      'embedded systems',
      'message framing',
      'cross-platform communication',
    ],
  },
});

// Keep whatever expressive-code settings the shared defaults bring, and add the sf grammar.
const defaultExpressiveCode =
  typeof starlightDefaults.expressiveCode === 'object' ? starlightDefaults.expressiveCode : {};
const expressiveCode = {
  ...defaultExpressiveCode,
  shiki: {
    ...(defaultExpressiveCode.shiki ?? {}),
    langs: [...(defaultExpressiveCode.shiki?.langs ?? []), sfGrammar],
  },
};

// https://astro.build/config
export default defineConfig({
  site: 'https://struct-frame.mylonics.com',
  integrations: [
    starlight({
      title: 'Struct Frame',
      description:
        'A cross-platform code generation framework for Protocol Buffer serialization. Generate C, C++, TypeScript, Python, and GraphQL code with framing and parsing utilities for structured message communication.',
      logo: {
        src: './src/assets/logo.png',
      },
      favicon: '/favicon.ico',
      ...starlightDefaults,
      expressiveCode,
      // Override social links with the object format required by Starlight 0.32
      // (mylonics-styles returns an array format which is incompatible)
      social: {
        github: 'https://github.com/mylonics/struct-frame',
      },
      sidebar: [
        {
          label: 'Getting Started',
          items: [
            { label: 'Installation', slug: 'getting-started/installation' },
            { label: 'Quick Start', slug: 'getting-started/quick-start' },
          ],
        },
        {
          label: 'Basic Usage',
          items: [
            {
              label: 'Message Definitions',
              slug: 'basic-usage/message-definitions',
            },
            {
              label: 'Code Generation',
              slug: 'basic-usage/code-generation',
            },
            {
              label: 'Language Examples',
              slug: 'basic-usage/language-examples',
            },
            { label: 'Framing', slug: 'basic-usage/framing' },
            {
              label: 'Framing Details',
              slug: 'basic-usage/framing-details',
            },
          ],
        },
        {
          label: 'Extended Features',
          items: [
            {
              label: 'SDK Overview',
              slug: 'extended-features/sdk-overview',
            },
            { label: 'C++ SDK', slug: 'extended-features/cpp-sdk' },
            {
              label: 'TypeScript/JavaScript SDK',
              slug: 'extended-features/typescript-sdk',
            },
            { label: 'Python SDK', slug: 'extended-features/python-sdk' },
            { label: 'C# SDK', slug: 'extended-features/csharp-sdk' },
            { label: 'Rust SDK', slug: 'extended-features/rust-sdk' },
            { label: 'System Messages', slug: 'extended-features/system-frames' },
            { label: 'Heartbeat and Nodes', slug: 'extended-features/heartbeat' },
            { label: 'Latency and Link Tests', slug: 'extended-features/link-tests' },
            {
              label: 'Advanced Features',
              slug: 'extended-features/custom-features',
            },
          ],
        },
        {
          label: 'Reference',
          items: [
            {
              label: 'Build Integration',
              slug: 'reference/build-integration',
            },
            { label: 'CLI Reference', slug: 'reference/cli-reference' },
            { label: 'Testing', slug: 'reference/testing' },
            { label: 'Conformance', slug: 'reference/conformance' },
            { label: 'Development', slug: 'reference/development' },
            {
              label: 'Documentation Coverage',
              slug: 'reference/documentation-coverage',
            },
            {
              label: 'Test Coverage',
              slug: 'reference/test-coverage',
            },
            {
              label: 'Test Stability Policy',
              slug: 'reference/test-stability',
            },
          ],
        },
      ],
    }),
  ],
});
