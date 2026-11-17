
# TaskForce AI – Multilingual Voice Agent

An AI-powered multilingual receptionist for TaskForce AI.

## Technology Stack

### Frontend
- Next.js
- TypeScript
- Tailwind CSS
- LiveKit Client

### Backend
- Python
- FastAPI
- Supabase PostgreSQL

### Voice Agent
- LiveKit Agents
- Google Speech-to-Text
- OpenAI GPT
- Azure Text-to-Speech

### Integrations
- Google Calendar API
- Gmail API

## Project Structure

- frontend/ - Customer demo and admin dashboard
- backend/ - Business logic and REST APIs
- agent/ - Real-time Python voice agent
- knowledge/ - Company knowledge documents
- scripts/ - Document ingestion scripts
- tests/ - Application tests

## Development

Frontend:
cd frontend
npm run dev

Backend:
cd backend
uv run fastapi dev main.py

Voice Agent:
cd agent
lk agent dev

## Command to start the complete project
powershell -ExecutionPolicy Bypass -File scripts\start-all.ps1
