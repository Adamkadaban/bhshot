import argparse
import json
from neo4j import GraphDatabase
from pprint import pprint

def parse(filename):
	dump = json.dumps(filename)



def query(username, password, host, query):

	jsonQuery="CALL apoc.export.json.query('%s', 'a.json', {useTypes:true, jsonFormat: \"JSON\"})" % query

	driver =  GraphDatabase.driver(host, auth=(username, password))

	driver.execute_query(jsonQuery)

	driver.close()





if __name__ == '__main__':
	parser = argparse.ArgumentParser(description="A tool to either parse a JSON file or perform a query.")

	subparsers = parser.add_subparsers(dest='command', required=True, help='Sub-command to run')

	# Sub-parser for the 'parse' command
	parse_parser = subparsers.add_parser('parse', help='Parse a BHCE JSON file')
	parse_parser.add_argument('json_file', type=str, help='Path to the BHCE JSON file')

	# Sub-parser for the 'query' command
	query_parser = subparsers.add_parser('query', help='Perform a query')
	query_parser.add_argument('-u', '--username', type=str, required=True, help='Username for authentication')
	query_parser.add_argument('-p', '--password', type=str, required=True, help='Password for authentication')
	query_parser.add_argument('-U', '--uri', type=str, required=True, help='URI of neo4j database')
	query_parser.add_argument('-q', '--query', type=str, required=True, help='Query string')

	args = parser.parse_args()

	if args.command == 'parse':
	    parse(args.json_file)
	elif args.command == 'query':
	    query(args.username, args.password, args.uri, args.query)
	#query('neo4j', 'bloodhoundcommunityedition', 'bolt://localhost:7687', 'MATCH (n:User) WHERE n.hasspn=true RETURN n LIMIT 2')
