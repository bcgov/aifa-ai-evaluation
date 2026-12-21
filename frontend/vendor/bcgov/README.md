# BC Government design assets

Copied from the npm packages used by the tenant onboarding portal (`bcgov/ai-hub-tracking`), so this static UI gets the BC Gov look without a build step or a CDN.

| File | Source | Licence |
|---|---|---|
| `fonts/BCSans-*.woff2`, `bc-sans.css` | [`@bcgov/bc-sans`](https://www.npmjs.com/package/@bcgov/bc-sans) 2.1.0 (Regular, Italic, Bold, BoldItalic; woff2 only) | Package metadata says SIL; the package ships the Apache-2.0 text in `LICENSE-Apache-2.0.txt` |
| `design-tokens.css` | [`@bcgov/design-tokens`](https://www.npmjs.com/package/@bcgov/design-tokens) 3.2.0, `css/variables.css` (unchanged) | Apache-2.0 |
| `bcgov-logo.svg` | [`@bcgov/design-system-react-components`](https://www.npmjs.com/package/@bcgov/design-system-react-components) 0.6.1, `SvgBcLogo`; CSS fill classes inlined as `fill` attributes | Apache-2.0 |
| `bcds-footer.css` | Same package, `Footer.css`; changes are listed at the top of the file | Apache-2.0 |

The header, navigation and page styles in `../../css/base.css` follow the BC Design System as used on [ai-common-service.gov.bc.ca](https://ai-common-service.gov.bc.ca/); they are written for this app rather than copied.

The BC Gov logo is for official Government of British Columbia services only.

To update, install the newer packages in the portal (or any scratch folder) and copy the same files again.
