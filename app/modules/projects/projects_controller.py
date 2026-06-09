from fastapi import Depends, HTTPException
from starlette.responses import JSONResponse

from app.core.database import get_db
from app.modules.auth.auth_service import AuthService
from app.modules.projects.projects_service import ProjectService
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)


class ProjectController:
    @staticmethod
    async def get_project_list(
        user=Depends(AuthService.check_auth), db=Depends(get_db)
    ):
        user_id = user["user_id"]
        try:
            project_service = ProjectService(db)
            project_list = await project_service.list_projects(user_id)
            return project_list
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @staticmethod
    async def delete_project(
        project_id: str, user=Depends(AuthService.check_auth), db=Depends(get_db)
    ):
        project_service = ProjectService(db)
        try:
            # 1. Clean up Neo4j knowledge graph (nodes + edges)
            import os

            from app.modules.parsing.graph_construction.code_graph_service import (
                CodeGraphService,
            )

            neo4j_uri = os.environ.get("NEO4J_URI", "bolt://localhost:7687")
            neo4j_user = os.environ.get("NEO4J_USERNAME", "neo4j")
            neo4j_password = os.environ.get("NEO4J_PASSWORD", "")

            code_graph_service = None
            try:
                code_graph_service = CodeGraphService(
                    neo4j_uri, neo4j_user, neo4j_password, db
                )
                code_graph_service.cleanup_graph(project_id)
                logger.info(
                    "Cleaned up Neo4j graph for project: %s", project_id
                )
            except Exception as neo4j_err:
                logger.warning(
                    "Neo4j graph cleanup failed for project %s: %s",
                    project_id,
                    neo4j_err,
                )
            finally:
                if code_graph_service is not None:
                    code_graph_service.close()

            # 2. Delete the project record from PostgreSQL
            await project_service.delete_project(project_id)
            return JSONResponse(
                status_code=200,
                content={"message": "Project deleted successfully.", "id": project_id},
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"{str(e)}")
