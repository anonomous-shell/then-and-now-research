import os
import serpapi
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("SERPAPI_KEY")

client = serpapi.Client(api_key=API_KEY)

actor = input("Enter actor name: ")
show = input("Enter show name: ")

query = f'"{actor}" "{show}"'

print("\nSearching Google Images...")
print("Query:", query)

results = client.search(
    engine="google_images",
    q=query
)

images = results.get("images_results", [])

print(f"\nFound {len(images)} images\n")

for i, image in enumerate(images[:10], start=1):

    print(f"--- Image {i} ---")
    print("Title:", image.get("title"))
    print("Source:", image.get("source"))
    print("Image URL:", image.get("original"))
    print("Thumbnail:", image.get("thumbnail"))
    print()

    