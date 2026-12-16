# LinkedIn Profile Extractor

Turn a spreadsheet of LinkedIn person URLs into one JSON file per matched profile. Each run uses **one provider** — People Data Labs (PDL) Person Enrichment or CoreSignal Base Employee. The extractor sends profile identifiers to that provider. You do not need a LinkedIn login.

This guide uses Windows PowerShell. For macOS or Linux, see [Other operating systems](#other-operating-systems). You can verify the setup offline before spending API credits.

## 1. Get the project

Install [Python 3.13](https://www.python.org/downloads/windows/) or newer. The examples use 3.13. If you use a newer version, replace `-3.13` with its version below.

Choose one way to get the code.

- **Download ZIP** — Open the [PDL and CoreSignal branch](https://github.com/avnish567/linkedin-profile-data-extractor--updated-code/tree/feature/pdl_coresignal_data_extractor), choose **Code → Download ZIP**, and extract it. Open PowerShell in the extracted folder containing `run.bat`, `pyproject.toml`, and `src`.
- **Git** — With [Git](https://git-scm.com/downloads) installed, run these commands in the parent folder.

```powershell
git clone --branch feature/pdl_coresignal_data_extractor https://github.com/avnish567/linkedin-profile-data-extractor--updated-code.git
cd linkedin-profile-data-extractor--updated-code
```

If you already have this branch locally, open the project folder directly. In [VS Code](https://code.visualstudio.com/), use **File → Open Folder**, then **Terminal → New Terminal** and select PowerShell.

## 2. Install and verify

Run these commands from the project folder. The launcher uses the project's virtual environment directly, so activation is optional.

```powershell
py -3.13 --version
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\run.bat run --help
```

You should see options including `--input`, `--provider`, and `--max-profiles`. On subsequent runs, start at step 4.

## 3. Try one offline lookup

This optional test creates a sample CSV and uses synthetic data. It makes no provider requests and needs no key. Use a fresh demo folder so the example does not overwrite existing results.

```powershell
New-Item -ItemType Directory -Path .\output\demo -Force | Out-Null
"LinkedIn URL", "https://www.linkedin.com/in/example-person/" | Set-Content .\output\demo\demo.csv -Encoding ascii
.\run.bat run --input .\output\demo\demo.csv --output .\output\demo --fake --no-open
Get-Content .\output\demo\profiles\example-person.json
```

Expect **1 OK, 0 Unreachable, 0 Not Processed**. This confirms spreadsheet reading and JSON writing. Only a live lookup can verify your API access.

## 4. Prepare your candidates and key

Create `candidates.xlsx` beside `run.bat`. The workbook is excluded from Git. You can also use an existing `.xlsx`, `.xlsm`, or `.csv` file. Quote paths containing spaces.

| Cell | Enter |
| --- | --- |
| A1 | `LinkedIn URL` |
| A2 | A real person URL such as `https://www.linkedin.com/in/profile-handle/` |
| A3 onward | One additional person URL per row |

Replace the example handle with a real one. Use person profiles under `/in/`. Company pages and search results are unsuitable. Save the file before running.

Obtain a key with access to your chosen product and check your available credits.

| Terminal choice | Product | Optional environment variable |
| --- | --- | --- |
| `1` | [PDL Person Enrichment](https://docs.peopledatalabs.com/docs/quickstart-person-enrichment-api) | `PDL_API_KEY` |
| `2` | [CoreSignal Base Employee](https://docs.coresignal.com/api-introduction/apis-overview) | `CORESIGNAL_API_KEY` |

Use only data you are authorized to process. Keep keys out of spreadsheets, scripts, and Git. Treat input files, output records, and reports as private.

## 5. Run one live lookup

Choose **one** command below. When prompted, select the matching number and press Enter. Paste your key at the hidden prompt and press Enter again. No characters appear while you type. If the key is already set in the environment, press Enter to use it.

**PDL** — Select `1`. This example sets a dedicated output directory.

```powershell
.\run.bat run --input .\candidates.xlsx --provider pdl --output .\output_via_PDL_API --max-profiles 1 --no-open
```

**CoreSignal** — Select `2`. The destination is fixed at `Output_Via_CoreSignal_API`. Omit `--output`.

```powershell
.\run.bat run --input .\candidates.xlsx --provider coresignal --max-profiles 1 --no-open
```

The terminal still asks for a selection when you pass `--provider`. It cancels if your selection differs. For a fully prompted run without a one-profile limit, use `.\run.bat`.

## 6. Check the results

Look for **Execution finished** and the output path. Open that folder in Explorer or VS Code.

| File inside the output folder | What to check |
| --- | --- |
| `profiles/<handle>.json` | For each match, check `meta.source_url`, `meta.missing_fields`, and the returned `profile` fields. |
| `run_summary.json` | Review totals for successful, unreachable, duplicate, and unprocessed rows. |
| `unreachable_profiles.xlsx` | When generated, use `input_row`, `reason`, and `detail` to investigate unsuccessful rows. |

For example, inspect the PDL summary and open the profiles folder with PowerShell.

```powershell
Get-Content .\output_via_PDL_API\run_summary.json
Invoke-Item .\output_via_PDL_API\profiles
```

### What a successful lookup confirms

**An OK result means the provider returned a usable record.** The extractor does not independently verify the accuracy or freshness of the data. The `fetched_at` timestamp records when the extractor retrieved the profile. The provider may have collected the information much earlier.

For important records, compare the name, current employer, title, and employment dates with a trusted recent source. To compare providers, put the same candidate in a one-row workbook and run both commands in step 5. Each provider may charge separately. Review disagreements before using the data.

This version does not automatically merge providers, score match confidence, report [PDL job verification dates](https://docs.peopledatalabs.com/docs/fields), or call the [CoreSignal Real-time Employee API](https://docs.coresignal.com/employee-data/real-time-employee-api). Repeating a lookup may return the same record.

## 7. Process the full spreadsheet

After checking the sample, run **one** of these commands. The extractor starts again from the first row, so the sample may cost another credit. Duplicate URLs are skipped within a run.

```powershell
# PDL
.\run.bat run --input .\candidates.xlsx --provider pdl --output .\output_via_PDL_API
```

```powershell
# CoreSignal
.\run.bat run --input .\candidates.xlsx --provider coresignal
```

**Back up previous results before rerunning.** A new lookup can overwrite a matching JSON file or remove the previous file if that lookup fails. Avoid `--prune-stale` unless you intend to remove profiles absent from the current input. For PDL you can choose a new destination. For CoreSignal, copy the fixed output folder elsewhere first.

## Desktop interface and saved paths

For the GUI, set the selected provider's key in the same PowerShell session before launching. This example prompts privately for PDL. For CoreSignal, replace `PDL_API_KEY` with `CORESIGNAL_API_KEY`.

```powershell
$env:PDL_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'API key' -AsSecureString)).Password
.\run.bat gui
```

Select the provider and input file, confirm the output folder, and start extraction. Close the PowerShell session when finished to discard the session variable.

The extractor can remember paths in `.run_state.json`. PDL defaults to `output` when no destination is supplied, remembered, or configured. Run `.\run.bat reset` to forget saved paths without deleting credentials or results.

## Manual troubleshooting

These are suggested steps you can take if a run fails or returns unexpected results. Start with the terminal message and the `detail` column in `unreachable_profiles.xlsx` if the extractor created that report.

| Symptom | What to do |
| --- | --- |
| `py` or Python 3.13 cannot be found | Check the installed Python version, reopen PowerShell, and use the matching launcher version in step 2. |
| Missing virtual environment or module | Confirm the current folder contains `run.bat` and repeat step 2. |
| No valid URLs | Check the header and use complete personal profile URLs. Confirm you saved the correct file. |
| `0 OK` or `no_provider_match` | Read the report details. Check the URL and try the other provider if authorized. A lookup miss alone does not establish that the profile is gone. |
| Provider access error or exhausted credits | Verify the selected product, key, and credit balance before retrying. |
| Rate limit | Wait for the provider's reset window. Keep `--workers 1` and increase the delay with `--polite 3`. |
| Output folder conflict | Keep PDL and CoreSignal results separate. Run `.\run.bat reset` if an old saved path causes the conflict. |

## Other operating systems

For macOS or Linux, use a terminal in the project folder with Python 3.13 or later. Use the Python module in place of the Windows batch launcher. This example runs one PDL lookup.

```bash
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m profile_extractor run --input candidates.xlsx --provider pdl --output output_via_PDL_API --max-profiles 1 --no-open
```

For CoreSignal, use `--provider coresignal` and omit `--output output_via_PDL_API`.

## Offline tests for contributors

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```
