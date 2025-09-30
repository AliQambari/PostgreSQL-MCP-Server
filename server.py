#!/usr/bin/env python3
"""
PostgreSQL MCP Server

A Model Context Protocol server that provides:
- Database schema resources
- Read-only SQL query tools
- Data analysis prompts
- Table information and relationships
"""
from contextlib import asynccontextmanager

import asyncio
import os
import sys
import json
from typing import Any, Dict, List, Optional, Sequence
import asyncpg
from datetime import datetime, date
import logging

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from mcp.server.fastmcp import FastMCP
from mcp.types import (
    Resource,
    Tool,
    Prompt,
    TextContent,
    ImageContent,
    EmbeddedResource
)

from mcp.types import TextContent as TextContentType
@asynccontextmanager
async def lifespan(app: FastMCP):
    """Custom lifespan for database initialization and cleanup."""
    logger.info("Starting PostgreSQL MCP Server...")
    if await init_database():
        logger.info("MCP Server ready with database connection!")
    else:
        logger.warning("MCP Server starting without database connection")
    try:
        yield
    finally:
        logger.info("Shutting down PostgreSQL MCP Server...")
        await close_database()

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# MCP Server instance
mcp = FastMCP("postgresql-server",lifespan=lifespan)

# Global database connection pool
db_pool = None

class DatabaseConfig:
    """Database configuration from environment variables"""
    def __init__(self):
        self.host = os.getenv("POSTGRES_HOST", "localhost")
        self.port = int(os.getenv("POSTGRES_PORT", "5432"))
        self.database = os.getenv("POSTGRES_DB", "postgres")
        self.user = os.getenv("POSTGRES_USER", "postgres")
        self.password = os.getenv("POSTGRES_PASSWORD", "")
        self.ssl = os.getenv("POSTGRES_SSL", "prefer")
        
    @property
    def dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}?sslmode={self.ssl}"

config = DatabaseConfig()

async def init_database():
    """Initialize database connection pool"""
    global db_pool
    try:
        db_pool = await asyncpg.create_pool(
            host=config.host,
            port=config.port,
            database=config.database,
            user=config.user,
            password=config.password,
            ssl=config.ssl,
            min_size=1,
            max_size=10,
            command_timeout=30
        )
        logger.info(f"Connected to PostgreSQL database: {config.database}")
        return True
    except Exception as e:
        logger.error(f"Failed to connect to database: {str(e)}")
        return False

async def close_database():
    """Close database connection pool"""
    global db_pool
    if db_pool:
        await db_pool.close()
        logger.info("Database connection closed")

class QueryResult:
    """Helper class to format query results"""
    
    @staticmethod
    def serialize_value(value: Any) -> Any:
        """Serialize database values for JSON"""
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        elif isinstance(value, bytes):
            return value.hex()
        elif value is None:
            return None
        else:
            return value
    
    @staticmethod
    def format_results(rows: List[Dict], description: Optional[str] = None) -> Dict:
        """Format query results"""
        if not rows:
            return {
                "rows": [],
                "count": 0,
                "description": description or "No results found"
            }
        
        # Serialize all values
        serialized_rows = []
        for row in rows:
            serialized_row = {
                key: QueryResult.serialize_value(value) 
                for key, value in row.items()
            }
            serialized_rows.append(serialized_row)
        
        return {
            "rows": serialized_rows,
            "count": len(serialized_rows),
            "columns": list(rows[0].keys()) if rows else [],
            "description": description or f"Query returned {len(serialized_rows)} rows"
        }

# === RESOURCES ===
# Resources expose database schemas and table information

@mcp.resource("schema://tables")
async def get_database_tables() -> str:
    """Get all tables in the database with basic information"""
    if not db_pool:
        return "Database not connected"
    
    query = """
        SELECT 
            schemaname,
            tablename,
            tableowner,
            hasindexes,
            hasrules,
            hastriggers,
            rowsecurity
        FROM pg_tables 
        WHERE schemaname NOT IN ('information_schema', 'pg_catalog', 'pg_toast')
        ORDER BY schemaname, tablename;
    """
    
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(query)
            tables = [dict(row) for row in rows]
            
            result = {
                "database": config.database,
                "total_tables": len(tables),
                "tables": tables,
                "generated_at": datetime.now().isoformat()
            }
            
            return json.dumps(result, indent=2)
    except Exception as e:
        logger.error(f"Error fetching tables: {str(e)}")
        return f"Error fetching tables: {str(e)}"

@mcp.resource("schema://table/{table_name}")
async def get_table_schema(table_name: str) -> str:
    """Get detailed schema information for a specific table"""
    if not db_pool:
        return "Database not connected"
    
    # Get column information
    columns_query = """
        SELECT 
            column_name,
            data_type,
            character_maximum_length,
            is_nullable,
            column_default,
            ordinal_position
        FROM information_schema.columns 
        WHERE table_name = $1 
        AND table_schema NOT IN ('information_schema', 'pg_catalog')
        ORDER BY ordinal_position;
    """
    
    # Get constraints
    constraints_query = """
        SELECT 
            constraint_name,
            constraint_type,
            column_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu 
            ON tc.constraint_name = kcu.constraint_name
        WHERE tc.table_name = $1
        AND tc.table_schema NOT IN ('information_schema', 'pg_catalog');
    """
    
    # Get indexes
    indexes_query = """
        SELECT 
            indexname,
            indexdef
        FROM pg_indexes 
        WHERE tablename = $1
        AND schemaname NOT IN ('information_schema', 'pg_catalog');
    """
    
    try:
        async with db_pool.acquire() as conn:
            # Fetch all information
            columns = await conn.fetch(columns_query, table_name)
            constraints = await conn.fetch(constraints_query, table_name)
            indexes = await conn.fetch(indexes_query, table_name)
            
            # Get row count estimate
            count_query = f"SELECT COUNT(*) as estimated_rows FROM {table_name} LIMIT 1000;"
            try:
                count_result = await conn.fetchrow(count_query)
                row_count = count_result['estimated_rows'] if count_result else 0
            except:
                row_count = "Unknown"
            
            result = {
                "table_name": table_name,
                "columns": [dict(col) for col in columns],
                "constraints": [dict(constraint) for constraint in constraints],
                "indexes": [dict(idx) for idx in indexes],
                "estimated_row_count": row_count,
                "generated_at": datetime.now().isoformat()
            }
            
            return json.dumps(result, indent=2)
    except Exception as e:
        logger.error(f"Error fetching schema for {table_name}: {str(e)}")
        return f"Error fetching schema for {table_name}: {str(e)}"

@mcp.resource("schema://relationships")
async def get_table_relationships() -> str:
    """Get foreign key relationships between tables"""
    if not db_pool:
        return "Database not connected"
    
    query = """
        SELECT 
            tc.table_name as source_table,
            kcu.column_name as source_column,
            ccu.table_name as target_table,
            ccu.column_name as target_column,
            tc.constraint_name
        FROM information_schema.table_constraints AS tc 
        JOIN information_schema.key_column_usage AS kcu
            ON tc.constraint_name = kcu.constraint_name
        JOIN information_schema.constraint_column_usage AS ccu
            ON ccu.constraint_name = tc.constraint_name
        WHERE tc.constraint_type = 'FOREIGN KEY'
        AND tc.table_schema NOT IN ('information_schema', 'pg_catalog')
        ORDER BY tc.table_name;
    """
    
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(query)
            relationships = [dict(row) for row in rows]
            
            result = {
                "database": config.database,
                "total_relationships": len(relationships),
                "foreign_keys": relationships,
                "generated_at": datetime.now().isoformat()
            }
            
            return json.dumps(result, indent=2)
    except Exception as e:
        logger.error(f"Error fetching relationships: {str(e)}")
        return f"Error fetching relationships: {str(e)}"

# === TOOLS ===
# Tools provide read-only SQL query capabilities

@mcp.tool()
async def execute_read_query(sql: str, limit: int = 100) -> str:
    """
    Execute a read-only SQL query against the database.
    
    Args:
        sql: The SQL query to execute (SELECT statements only)
        limit: Maximum number of rows to return (default: 100, max: 1000)
    
    Returns:
        JSON string with query results
    """
    if not db_pool:
        return json.dumps({"error": "Database not connected"})
    
    # Security: Only allow SELECT statements
    sql_upper = sql.strip().upper()
    if not sql_upper.startswith('SELECT'):
        return json.dumps({
            "error": "Only SELECT queries are allowed",
            "provided_query": sql[:100] + "..." if len(sql) > 100 else sql
        })
    
    # Prevent potentially harmful operations
    dangerous_keywords = ['DROP', 'DELETE', 'INSERT', 'UPDATE', 'CREATE', 'ALTER', 'TRUNCATE']
    if any(keyword in sql_upper for keyword in dangerous_keywords):
        return json.dumps({
            "error": "Query contains prohibited keywords",
            "prohibited_keywords": [kw for kw in dangerous_keywords if kw in sql_upper]
        })
    
    # Limit validation
    limit = min(max(1, limit), 1000)  # Ensure limit is between 1 and 1000
    
    # Add LIMIT if not present
    if 'LIMIT' not in sql_upper:
        sql = sql.rstrip(';') + f' LIMIT {limit};'
    
    try:
        async with db_pool.acquire() as conn:
            start_time = datetime.now()
            rows = await conn.fetch(sql)
            execution_time = (datetime.now() - start_time).total_seconds()
            
            result = QueryResult.format_results(
                [dict(row) for row in rows],
                f"Query executed successfully in {execution_time:.3f} seconds"
            )
            result["execution_time_seconds"] = execution_time
            result["query"] = sql
            
            return json.dumps(result, indent=2)
            
    except Exception as e:
        logger.error(f"Query execution error: {str(e)}")
        return json.dumps({
            "error": str(e),
            "query": sql,
            "execution_time_seconds": 0
        })

@mcp.tool()
async def describe_table(table_name: str) -> str:
    """
    Get comprehensive information about a specific table.
    
    Args:
        table_name: Name of the table to describe
    
    Returns:
        JSON string with table structure and sample data
    """
    if not db_pool:
        return json.dumps({"error": "Database not connected"})
    
    try:
        async with db_pool.acquire() as conn:
            # Get table structure
            structure_query = """
                SELECT 
                    column_name,
                    data_type,
                    character_maximum_length,
                    is_nullable,
                    column_default
                FROM information_schema.columns 
                WHERE table_name = $1
                ORDER BY ordinal_position;
            """
            
            # Get sample data
            sample_query = f"SELECT * FROM {table_name} LIMIT 5;"
            
            structure = await conn.fetch(structure_query, table_name)
            sample_data = await conn.fetch(sample_query)
            
            # Get row count
            count_query = f"SELECT COUNT(*) as total_rows FROM {table_name};"
            count_result = await conn.fetchrow(count_query)
            
            result = {
                "table_name": table_name,
                "structure": [dict(col) for col in structure],
                "total_rows": count_result['total_rows'] if count_result else 0,
                "sample_data": [dict(row) for row in sample_data],
                "sample_count": len(sample_data)
            }
            
            return json.dumps(result, indent=2, default=QueryResult.serialize_value)
            
    except Exception as e:
        logger.error(f"Error describing table {table_name}: {str(e)}")
        return json.dumps({"error": str(e), "table_name": table_name})

@mcp.tool()
async def get_table_stats(table_name: str) -> str:
    """
    Get statistical information about a table's data.
    
    Args:
        table_name: Name of the table to analyze
    
    Returns:
        JSON string with table statistics
    """
    if not db_pool:
        return json.dumps({"error": "Database not connected"})
    
    try:
        async with db_pool.acquire() as conn:
            # Get numeric columns for statistics
            numeric_columns_query = """
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name = $1 
                AND data_type IN ('integer', 'bigint', 'decimal', 'numeric', 'real', 'double precision', 'smallint');
            """
            
            numeric_columns = await conn.fetch(numeric_columns_query, table_name)
            
            stats = {
                "table_name": table_name,
                "total_rows": 0,
                "numeric_statistics": {}
            }
            
            # Get total row count
            count_query = f"SELECT COUNT(*) as total FROM {table_name};"
            count_result = await conn.fetchrow(count_query)
            stats["total_rows"] = count_result['total'] if count_result else 0
            
            # Get statistics for numeric columns
            for col_row in numeric_columns:
                col_name = col_row['column_name']
                stats_query = f"""
                    SELECT 
                        MIN({col_name}) as min_value,
                        MAX({col_name}) as max_value,
                        AVG({col_name}) as avg_value,
                        COUNT({col_name}) as non_null_count,
                        COUNT(*) - COUNT({col_name}) as null_count
                    FROM {table_name};
                """
                
                col_stats = await conn.fetchrow(stats_query)
                if col_stats:
                    stats["numeric_statistics"][col_name] = dict(col_stats)
            
            return json.dumps(stats, indent=2, default=QueryResult.serialize_value)
            
    except Exception as e:
        logger.error(f"Error getting stats for {table_name}: {str(e)}")
        return json.dumps({"error": str(e), "table_name": table_name})

# === PROMPTS ===
# Prompts provide templates for common data analysis tasks

@mcp.prompt()
async def analyze_table_data(table_name: str) -> List[TextContentType]:
    """
    Generate a comprehensive data analysis prompt for a specific table.
    
    Args:
        table_name: Name of the table to analyze
    """
    schema_info = await get_table_schema(table_name)
    
    prompt_text = f"""
# Data Analysis for Table: {table_name}

## Table Schema Information:
{schema_info}

## Suggested Analysis Queries:

### 1. Basic Data Overview
```sql
SELECT COUNT(*) as total_rows FROM {table_name};
```

### 2. Data Quality Check
```sql
SELECT 
    column_name,
    COUNT(*) as total_rows,
    COUNT(column_name) as non_null_rows,
    COUNT(*) - COUNT(column_name) as null_rows,
    ROUND(100.0 * COUNT(column_name) / COUNT(*), 2) as completeness_pct
FROM information_schema.columns 
CROSS JOIN {table_name}
WHERE table_name = '{table_name}'
GROUP BY column_name
ORDER BY completeness_pct DESC;
```

### 3. Sample Data Exploration
```sql
SELECT * FROM {table_name} 
ORDER BY RANDOM() 
LIMIT 10;
```

## Analysis Questions to Consider:
1. What is the data quality like? Are there missing values?
2. What are the data distributions for key columns?
3. Are there any obvious outliers or anomalies?
4. What time periods does the data cover?
5. Are there patterns or trends in the data?

## Next Steps:
- Run the suggested queries to understand the data structure
- Identify key metrics and KPIs relevant to your business
- Look for relationships with other tables
- Consider data cleaning or transformation needs
"""
    
    return [TextContentType(type="text", text=prompt_text)]

@mcp.prompt()
async def performance_analysis() -> List[TextContentType]:
    """Generate a database performance analysis prompt."""
    
    prompt_text = """
# Database Performance Analysis

## Table Size Analysis
```sql
SELECT 
    schemaname,
    tablename,
    pg_size_pretty(pg_total_relation_size(schemaname||'.'||tablename)) as size,
    pg_total_relation_size(schemaname||'.'||tablename) as size_bytes
FROM pg_tables 
WHERE schemaname NOT IN ('information_schema', 'pg_catalog')
ORDER BY size_bytes DESC;
```

## Index Usage Analysis
```sql
SELECT 
    schemaname,
    tablename,
    indexname,
    idx_scan as index_scans,
    idx_tup_read as tuples_read,
    idx_tup_fetch as tuples_fetched
FROM pg_stat_user_indexes
ORDER BY idx_scan DESC;
```

## Query Performance Monitoring
```sql
SELECT 
    query,
    calls,
    total_time,
    mean_time,
    rows
FROM pg_stat_statements 
ORDER BY total_time DESC 
LIMIT 10;
```

## Connection and Activity
```sql
SELECT 
    state,
    COUNT(*) as connection_count
FROM pg_stat_activity 
GROUP BY state;
```

## Performance Optimization Tips:
1. Identify large tables that might need partitioning
2. Check for unused indexes that can be dropped
3. Monitor slow queries and optimize them
4. Ensure proper indexing on frequently queried columns
5. Consider connection pooling for high-traffic applications
"""
    
    return [TextContentType(type="text", text=prompt_text)]

@mcp.prompt()
async def data_quality_report() -> List[TextContentType]:
    """Generate a comprehensive data quality analysis prompt."""
    
    prompt_text = """
# Comprehensive Data Quality Report

## 1. Null Value Analysis
Run this query for each important table to check data completeness:

```sql
-- Replace 'your_table_name' with actual table name
SELECT 
    'your_table_name' as table_name,
    'column_name' as column_name,
    COUNT(*) as total_rows,
    COUNT(column_name) as non_null_count,
    COUNT(*) - COUNT(column_name) as null_count,
    ROUND(100.0 * (COUNT(*) - COUNT(column_name)) / COUNT(*), 2) as null_percentage
FROM your_table_name;
```

## 2. Duplicate Detection
```sql
-- Check for duplicate records
SELECT 
    column1, column2, column3,  -- Replace with your key columns
    COUNT(*) as duplicate_count
FROM your_table_name
GROUP BY column1, column2, column3
HAVING COUNT(*) > 1
ORDER BY duplicate_count DESC;
```

## 3. Data Range and Distribution Analysis
```sql
-- For numeric columns
SELECT 
    MIN(numeric_column) as min_value,
    MAX(numeric_column) as max_value,
    AVG(numeric_column) as avg_value,
    STDDEV(numeric_column) as std_deviation,
    COUNT(DISTINCT numeric_column) as distinct_values
FROM your_table_name;
```

## 4. Text Data Quality
```sql
-- Check for inconsistent text formatting
SELECT 
    text_column,
    COUNT(*) as frequency,
    LENGTH(text_column) as text_length
FROM your_table_name
GROUP BY text_column, LENGTH(text_column)
ORDER BY frequency DESC;
```

## 5. Date/Time Data Quality
```sql
-- Analyze date ranges and identify outliers
SELECT 
    MIN(date_column) as earliest_date,
    MAX(date_column) as latest_date,
    COUNT(*) as total_records,
    COUNT(DISTINCT DATE(date_column)) as unique_dates
FROM your_table_name;
```

## Data Quality Checklist:
- [ ] Check for missing/null values in critical columns
- [ ] Identify and handle duplicate records
- [ ] Validate data ranges and identify outliers
- [ ] Check referential integrity between related tables
- [ ] Verify data formats and consistency
- [ ] Analyze data distribution patterns
- [ ] Check for orphaned records
- [ ] Validate business rules and constraints

## Recommendations:
1. Set up automated data quality monitoring
2. Implement data validation rules at ingestion
3. Create data quality dashboards
4. Establish data quality metrics and SLAs
5. Regular data profiling and cleansing processes
"""
    
    return [TextContentType(type="text", text=prompt_text)]



def main():
    """Main entry point"""
    import argparse
    
    parser = argparse.ArgumentParser(description="PostgreSQL MCP Server")
    parser.add_argument("--host", default="localhost", help="Database host")
    parser.add_argument("--port", type=int, default=5432, help="Database port")
    parser.add_argument("--database", required=False, help="Database name")
    parser.add_argument("--user", required=False, help="Database user")
    parser.add_argument("--password", help="Database password")
    
    args = parser.parse_args()
    
    # Set environment variables from command line args
    os.environ["POSTGRES_HOST"] = args.host
    os.environ["POSTGRES_PORT"] = str(args.port)
    if args.database:
        os.environ["POSTGRES_DB"] = args.database
    if args.user:
        os.environ["POSTGRES_USER"] = args.user
    if args.password:
        os.environ["POSTGRES_PASSWORD"] = args.password
    
    # Run the MCP server
    mcp.run(transport="stdio")

if __name__ == "__main__":
    main()