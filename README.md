# LinkedIn Profile Extractor

Enrich LinkedIn profile URLs from an Excel or CSV spreadsheet using People Data Labs (PDL) Person Enrichment or the CoreSignal Base Employee API. Each matching record is saved as a profile JSON file. Choose the provider in the terminal before each run.

## Run the extractor

After setup, launch `.\run.bat` in PowerShell.

1. Enter the path to the Excel file containing the LinkedIn URLs.
2. Choose **1** for PDL or **2** for CoreSignal.
3. Paste the selected provider's API key at the hidden prompt and press Enter.
4. Open the output folder shown by the extractor. Matched profiles are in `profiles` and totals are in `run_summary.json`.

CoreSignal writes to `Output_Via_CoreSignal_API`. PDL uses the selected or remembered output folder, defaulting to `output`.

## 1. Open the GitHub project in VS Code on Windows

1. Install Python 3.13, VS Code, and Microsoft's **Python** extension for VS Code. [Python for Windows](https://www.python.org/downloads/windows/) · [VS Code](https://code.visualstudio.com/download) · [Python extension](https://marketplace.visualstudio.com/items?itemName=ms-python.python)
2. On the GitHub repository page, select **Code → Download ZIP**, then extract the ZIP. If you already use Git, you can clone the repository instead. [GitHub download guide](https://docs.github.com/en/repositories/working-with-files/using-files/downloading-source-code-archives)
3. In VS Code, select **File → Open Folder**. Choose the extracted or cloned folder containing `run.bat`, `pyproject.toml`, and `src`.
4. Select **Terminal → New Terminal** and choose **PowerShell** from the terminal dropdown. Run `py -3.13 --version` to confirm Python 3.13 is available.

## 2. Create the virtual environment and install the extractor

Run these commands once per download, from the project folder:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

Press **Ctrl+Shift+P**, run **Python: Select Interpreter**, and choose `.venv\Scripts\python.exe` from this project. If it isn’t listed, choose **Enter interpreter path** and browse to that file. The commands in this guide use the project interpreter directly, so activation is optional. [VS Code environment guide](https://code.visualstudio.com/docs/python/environments)

## 3. Prepare your input spreadsheet

Create your own **`candidates.xlsx`** beside `run.bat`. The private input workbook is excluded from GitHub. In cell **A1**, enter `LinkedIn URL`. Starting at **A2**, paste one real LinkedIn person profile URL per row, in the form `https://www.linkedin.com/in/profile-handle/`. Save the workbook. You can also use an existing `.xlsm` or `.csv` file by passing its path in the run command.

## 4. Have your API key ready

Use a PDL key with Person Enrichment access or a CoreSignal key with Base Employee access. The terminal asks for the selected key during extraction. If the matching environment variable is already set, press Enter to use it.

## 5. Run one profile and open the JSON

Test one candidate from `candidates.xlsx` in the same PowerShell window.

```powershell
.\run.bat .\candidates.xlsx .\output_via_PDL_API --max-profiles 1 --no-open
```

If the terminal shows **1 OK**, expand **output_via_PDL_API → profiles** in the VS Code Explorer and click the JSON file named after the profile handle. You can also open the results folder from PowerShell:

```powershell
Invoke-Item .\output_via_PDL_API\profiles
```

For **0 OK**, check the terminal message and the `detail` column in `output_via_PDL_API\unreachable_profiles.xlsx` if that report was created. The run totals are in `output_via_PDL_API\run_summary.json`.

## 6. Run the full spreadsheet

```powershell
.\run.bat .\candidates.xlsx .\output_via_PDL_API --no-open
```

This starts at the beginning of the spreadsheet, including the profile used for the test. Each successful lookup can use a PDL credit. Running again in the same output folder replaces the JSON for each successful match. To keep both versions, pass a different output folder.

The input supports .xlsx, .xlsm, and .csv files. A normal run deduplicates URLs and issues one enrichment lookup per unique profile within the requested limit. A 429 response can trigger one retry. Use --workers to control concurrency and --max-profiles to cap lookups. Workers share the same account limits.

## Output and provider responses

- Matched profiles are written to `profiles/<slug>.json`. Name, headline, summary (About), location, work history, education, skills, certifications, languages, and contact fields are populated when returned. Field access depends on your PDL plan. Availability flags on the free plan are omitted from contact details.
- The profile includes `job_title`, `city`, `state` (state, province, or region), and `country` when PDL supplies text values. If the full location is unavailable, the extractor combines the available location parts. The current role appears first in Experience with dates ending in `Present` when PDL identifies it.
- PDL lookup misses are recorded as no_provider_match in unreachable_profiles.xlsx. The report distinguishes these misses from invalid URLs. run_summary.json includes counts for successful, unsuccessful, and unprocessed rows.
- Access errors and exhausted credits stop the run. The client honors rate-limit reset headers for waits up to 60 seconds and stops if the wait is longer or the retry is also limited. Requests already in flight may finish.

The provider documents its lookup behavior, field entitlements, and permitted uses. [Person Enrichment](https://docs.peopledatalabs.com/docs/quickstart-person-enrichment-api) · [Field bundles](https://docs.peopledatalabs.com/docs/person-data-field-bundles) · [Acceptable data use](https://privacy.peopledatalabs.com/policies?name=acceptable-data-use-policy)

## GUI and saved paths

Run `.\run.bat gui` to open the desktop interface. Set PDL_API_KEY or CORESIGNAL_API_KEY in the environment before launching the GUI. The terminal workflow still accepts a hidden key at the prompt.

Run `.\run.bat reset` to forget input and output paths. This leaves credentials and existing results untouched. The extractor accepts API records only. Archived HTML reprocessing and browser login are no longer supported.

## Offline tests

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```
