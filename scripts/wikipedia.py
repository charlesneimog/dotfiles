import wikipediaapi

wiki = wikipediaapi.Wikipedia(
    user_agent="MyApp/1.0 (charlesneimog@outlook.com)", language="pt"
)

page = wiki.page("Revolução dos Cravos")

if page.exists():
    print(page.summary)
