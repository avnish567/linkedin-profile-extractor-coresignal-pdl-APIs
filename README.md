# LinkedIn Profile Extractor

Start with an Excel file of LinkedIn profile links. The extractor looks up each person through People Data Labs (PDL) or CoreSignal and saves one JSON file per match. You don't need a LinkedIn login.

## 1. What you need

- A Windows computer with [Python 3.13 or newer](https://www.python.org/downloads/windows/).
- An account with [People Data Labs (PDL)](https://www.peopledatalabs.com/signup) or [CoreSignal](https://dashboard.coresignal.com/sign-up). Get your API key from the provider's dashboard and check that you have credits available.
- Optional: [VS Code](https://code.visualstudio.com/) for viewing the results.

## 2. Download and set up the project

1. Open the [project on GitHub](https://github.com/avnish567/linkedin-profile-extractor-coresignal-pdl-APIs/tree/feature/pdl_coresignal_data_extractor) and select **Code > Download ZIP**.
2. Right-click the downloaded ZIP file and choose **Extract All**.
3. Open the extracted folder that contains `run.bat`. Click the File Explorer address bar, type `powershell`, and press **Enter**.
4. Check your Python version.

```powershell
py -3 --version
```

If you see Python 3.13 or newer, run these two commands one at a time. You only need to do this once per download.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

## 3. Prepare your Excel file

Create a workbook called **`candidates.xlsx`** and save it in the same folder as `run.bat`.

Type `LinkedIn URL` in cell **A1**. Starting in **A2**, paste one person's profile link per row. Replace these examples with real links and save the workbook.

| Cell | Column A |
| --- | --- |
| A1 | LinkedIn URL |
| A2 | `https://www.linkedin.com/in/example-person-1/` |
| A3 | `https://www.linkedin.com/in/example-person-2/` |

## 4. Run the extractor

In the same PowerShell window, choose **one** command.

**Try the first valid profile**

```powershell
.\run.bat run --input .\candidates.xlsx --max-profiles 1 --no-open
```

**Run the full spreadsheet**

```powershell
.\run.bat run --input .\candidates.xlsx --no-open
```

1. Type **1** for PDL or **2** for CoreSignal and press **Enter**.
2. If prompted, paste your API key and press **Enter**. The key stays hidden while you type. Windows Credential Manager saves it for future runs.

Each lookup may use credits. A full run checks the first profile again, even if you already tried it.

## 5. Find your results

When PowerShell shows **Execution finished**, open the output folder shown in the terminal. PDL always saves results in `output_via_PDL_API` and CoreSignal uses `Output_Via_CoreSignal_API`.

| Open | What you'll find |
| --- | --- |
| `profiles` | One JSON file per matched profile. Open it in Notepad or VS Code. |
| `run_summary.json` | Counts of successful, unsuccessful, and unprocessed profiles. |
| `unreachable_profiles.xlsx` | If a lookup failed, check the **detail** column for the reason. |

Back up results you want to keep before rerunning the same profiles.

## 6. Manage saved API keys

Run either command from the project folder, then select **1** for PDL or **2** for CoreSignal.

**Save or replace a key**

```powershell
.\run.bat update-key
```

**Remove a saved key from this Windows account**

```powershell
.\run.bat remove-key
```

Removing a saved key leaves the other provider's key unchanged.
