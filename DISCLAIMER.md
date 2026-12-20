# Disclaimer

CodeAgent (AI Studio) is an independent, non-commercial open-source project released under the [MIT License](LICENSE).
This document explains the MIT license's "AS IS" clause in practical terms. It does not replace the license or modify it.

## 1. No warranty

The software is provided **"AS IS", without warranty of any kind**, express or implied. This includes, but is not
limited to, warranties of merchantability, fitness for a particular purpose and non-infringement.
No guarantee is given that the software is correct, secure, available or suitable for any purpose.

## 2. Limitation of liability

To the maximum extent permitted by applicable law, the authors, copyright holders and contributors are **not liable**
for any claim, damages or other liability arising from, out of or in connection with the software or its use.
This applies whether the claim is in contract, tort or otherwise. Covered damages include, without limitation:

- loss or corruption of data, files or source code (including changes made by the agent, MCP tools, cleanup or a GitHub push);
- damage caused by running AI-generated code, including code run in the local sandbox;
- security incidents, unauthorized access or leaked credentials;
- costs, fees, quota usage or account restrictions on third-party services;
- indirect, incidental, special or consequential damages, or lost profits.

## 3. AI-generated output

CodeAgent sends your prompts, and the files you attach, to the large language model (LLM) provider you configure.
Output produced by AI models may be **incorrect, insecure, incomplete or infringing**. You are solely responsible for:

- reviewing, testing and securing any generated code before you use, run, publish or deploy it;
- checking that generated or reused code and content comply with the applicable licenses and laws.

## 4. Third-party services

CodeAgent can connect to services that are **not** part of this project, for example:

- LLM providers (NVIDIA NIM, OpenAI-compatible APIs);
- GitHub;
- SMTP/email providers and ntfy.sh;
- MCP servers;
- CodeSandbox (artifact preview) and Google Fonts.

Your use of these services is governed by their own terms, privacy policies and pricing. You are responsible for:

- complying with those terms, including any usage limits;
- any data you send to them;
- any costs you incur.

When you use these features, data such as prompts, file contents and your IP address may be sent to these services.

## 5. Security responsibility

- CodeAgent is designed for **single-user use on a trusted computer and network**.
- LAN mode uses unencrypted HTTP.
- The sandbox is not an isolation boundary.
- MCP servers can execute commands.

You are responsible for how you install, configure and expose the application. See [SECURITY.md](SECURITY.md).

## 6. Trademarks and affiliation

This project is **not affiliated with, endorsed by or sponsored by** NVIDIA, GitHub, Microsoft, Google, CodeSandbox,
Anthropic, OpenAI or any other company. All product and company names are trademarks or registered trademarks of their
respective owners. They are used here only to identify compatible services.

## 7. Not legal advice

Nothing in this repository is legal advice. If you need certainty about your obligations, for example for commercial
use or redistribution, consult a qualified lawyer.
