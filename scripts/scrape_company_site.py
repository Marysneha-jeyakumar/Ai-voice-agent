
import os
import re
from pathlib import Path

from firecrawl import Firecrawl


# Project root
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Save original scraped pages here
OUTPUT_DIR = PROJECT_ROOT / "knowledge" / "_raw_website"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# Selected official TaskForce AI pages
PAGES = {
    "homepage": "https://www.taskforceai.tech/",

    "about": "https://www.taskforceai.tech/about/",

    "voice_agents":
        "https://www.taskforceai.tech/service/ai-voice-agents/",

    "workflow_agents":
        "https://www.taskforceai.tech/service/ai-workflows/",

    "document_processing":
        "https://www.taskforceai.tech/service/ai-document-processing/",

    "business_intelligence":
        "https://www.taskforceai.tech/service/business-intelligence/",

    "custom_software":
        "https://www.taskforceai.tech/service/custom-ai-software/",

    "booking_agents":
        "https://www.taskforceai.tech/service/ai-booking-agents/",

    "demo_information":
        "https://www.taskforceai.tech/book-demo/",

    # Use this blog page as a draft FAQ source.
    # Verify pricing and other claims internally.
    "faq_blog_draft":
        "https://www.taskforceai.tech/blog/ai-company-in-sri-lanka/",
}


def main():

    api_key = os.getenv("FIRECRAWL_API_KEY")

    if not api_key:
        raise RuntimeError(
            "FIRECRAWL_API_KEY environment variable is missing."
        )

    firecrawl = Firecrawl(api_key=api_key)

    total = len(PAGES)
    successful = 0
    failed = []

    print("\nTaskForce AI Website Extraction")
    print("--------------------------------")

    for index, (name, url) in enumerate(PAGES.items(), start=1):

        print(f"\n[{index}/{total}] Scraping: {name}")

        try:

            result = firecrawl.scrape(
                url,
                formats=["markdown"],
                only_main_content=True,
            )

            markdown = result.markdown

            if not markdown or not markdown.strip():

                print("WARNING: No Markdown content returned.")
                failed.append(name)
                continue

            output_file = OUTPUT_DIR / f"{name}.md"

            content = (
                f"<!-- Source URL: {url} -->\n\n"
                f"# Source: {name.replace('_', ' ').title()}\n\n"
                f"{markdown}\n"
            )

            output_file.write_text(
                content,
                encoding="utf-8",
            )

            successful += 1

            print(f"SUCCESS: Saved {output_file}")

        except Exception as error:

            print(f"FAILED: {name} - {error}")

            failed.append(name)

    print("\n--------------------------------")
    print("EXTRACTION SUMMARY")
    print("--------------------------------")

    print(f"Total pages: {total}")
    print(f"Successful: {successful}")
    print(f"Failed: {len(failed)}")

    if failed:
        print("Failed pages:", ", ".join(failed))

    print(f"\nOutput directory: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
