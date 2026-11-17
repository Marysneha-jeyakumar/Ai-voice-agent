"""Request and response models for the knowledge search API."""

from pydantic import BaseModel, Field, field_validator


class SearchRequest(BaseModel):
    question: str = Field(
        description="The customer's question, in any supported language.",
        max_length=500,
    )
    top_k: int | None = Field(
        default=None,
        ge=1,
        le=10,
        description="How many passages to return. Defaults to the server setting.",
    )

    @field_validator("question")
    @classmethod
    def question_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("question must not be blank")
        return value

    model_config = {
        "json_schema_extra": {
            "examples": [
                {"question": "What services does TaskForce AI provide?", "top_k": 4}
            ]
        }
    }


class SearchResult(BaseModel):
    content: str = Field(description="The retrieved company information.")
    source: str = Field(description="Source file, for example services.md.")
    relevance_score: float = Field(
        ge=0, le=1, description="Cosine similarity. Higher is more relevant."
    )

    # Source metadata
    title: str = Field(description="Title of the source document.")
    section: str = Field(description="Heading the passage came from.")
    chunk_index: int = Field(description="Position of this passage in its file.")
    chunk_count: int = Field(description="Number of passages in the file.")
    unverified: bool = Field(
        description="True if the text carries a [CONFIRM] marker and is not approved."
    )
    is_mock: bool = Field(description="True for made-up sample data used for testing.")
    source_urls: list[str] = Field(
        description="Official web pages the passage was written from."
    )


class SearchResponse(BaseModel):
    results: list[SearchResult]
    message: str | None = Field(
        default=None,
        description="Set when no passages were found, explaining why.",
    )
